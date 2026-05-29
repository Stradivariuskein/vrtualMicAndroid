/*
 * VirtualMic Android Client — mDNS Discovery Service.
 *
 * Uses Android's NsdManager to discover _virtualmic._udp.local services on
 * the local network. Resolves discovered services to obtain the server
 * hostname and port for UDP streaming.
 *
 * Exposes a callback-based API for simplicity. The callback is invoked on
 * the main thread whenever a server is found, lost, or an error occurs.
 */
package org.virtualmic

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import android.util.Log
import kotlinx.coroutines.*
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface

class DiscoveryService(private val context: Context) {

    companion object {
        private const val TAG = "DiscoveryService"
        const val SERVICE_TYPE: String = "_virtualmic._udp.local"
        private const val DISCOVERY_TIMEOUT_MS: Long = 15_000L
    }

    /**
     * Result of service discovery.
     */
    sealed class Result {
        /** Discovery started, searching for servers. */
        data object Searching : Result()

        /** A server has been found and resolved. */
        data class ServerFound(val hostname: String, val host: String, val port: Int) : Result()

        /** A previously-found server has gone away. */
        data class ServerLost(val hostname: String) : Result()

        /** Discovery timed out — no servers found. */
        data object Timeout : Result()

        /** Discovery stopped. */
        data object Stopped : Result()

        /** An error occurred. */
        data class Error(val message: String) : Result()
    }

    private val nsdManager: NsdManager =
        context.getSystemService(Context.NSD_SERVICE) as NsdManager

    private val wifiManager: WifiManager =
        context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager

    private var multicastLock: WifiManager.MulticastLock? = null

    private val mainHandler = Handler(Looper.getMainLooper())

    private var discoveryListener: NsdManager.DiscoveryListener? = null
    private var resolveListener: NsdManager.ResolveListener? = null

    private var resultCallback: ((Result) -> Unit)? = null
    private var isActive = false

    /**
     * Start mDNS discovery for VirtualMic servers.
     *
     * Scans for _virtualmic._udp.local services. On discovery, resolves the
     * service to obtain the hostname, IP address, and port. Results are
     * delivered via [callback] on the main thread.
     *
     * @param callback  Invoked with discovery results.
     */
    fun startDiscovery(callback: (Result) -> Unit) {
        if (isActive) {
            Log.w(TAG, "Discovery already active, stopping first")
            stopDiscovery()
        }

        resultCallback = callback
        isActive = true

        // Acquire multicast lock — required for mDNS on many devices
        multicastLock = wifiManager.createMulticastLock("VirtualMicDiscovery").apply {
            setReferenceCounted(false)
            acquire()
        }
        Log.d(TAG, "Multicast lock acquired")

        // Timeout handler — if no server is found within the timeout,
        // report Timeout and stop discovery.
        val timeoutRunnable = Runnable {
            if (isActive) {
                Log.d(TAG, "Discovery timed out after ${DISCOVERY_TIMEOUT_MS}ms")
                dispatchResult(Result.Timeout)
                stopDiscovery()
            }
        }
        mainHandler.postDelayed(timeoutRunnable, DISCOVERY_TIMEOUT_MS)

        // Reset timeout when a server is found (client found — no need to keep scanning)
        val clearTimeout: () -> Unit = { mainHandler.removeCallbacks(timeoutRunnable) }

        // ── Resolve Listener ─────────────────────────────────────────────

        resolveListener = object : NsdManager.ResolveListener {
            override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                Log.e(TAG, "Resolve failed for ${serviceInfo.serviceName}, error=$errorCode")
                dispatchResult(Result.Error("Resolve failed: error code $errorCode"))
            }

            override fun onServiceResolved(serviceInfo: NsdServiceInfo) {
                Log.d(TAG, "Service resolved: ${serviceInfo.serviceName} → " +
                        "${serviceInfo.host.hostAddress}:${serviceInfo.port}")

                clearTimeout()

                val hostname = serviceInfo.serviceName
                val host = serviceInfo.host.hostAddress ?: return
                val port = serviceInfo.port

                dispatchResult(Result.ServerFound(hostname, host, port))
            }
        }

        // ── Discovery Listener ───────────────────────────────────────────

        discoveryListener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(serviceType: String) {
                Log.d(TAG, "Discovery started for $serviceType")
                dispatchResult(Result.Searching)
            }

            override fun onDiscoveryStopped(serviceType: String) {
                Log.d(TAG, "Discovery stopped for $serviceType")
                clearTimeout()
                dispatchResult(Result.Stopped)
            }

            override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                Log.d(TAG, "Service found: ${serviceInfo.serviceName} (${serviceInfo.serviceType})")

                if (serviceInfo.serviceType != SERVICE_TYPE) {
                    Log.d(TAG, "Skipping wrong service type: ${serviceInfo.serviceType}")
                    return
                }

                // Resolve to get host and port
                nsdManager.resolveService(serviceInfo, resolveListener!!)
            }

            override fun onServiceLost(serviceInfo: NsdServiceInfo) {
                Log.d(TAG, "Service lost: ${serviceInfo.serviceName}")
                dispatchResult(Result.ServerLost(serviceInfo.serviceName))
            }

            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.e(TAG, "Start discovery failed for $serviceType, error=$errorCode")
                clearTimeout()
                isActive = false
                // Fallback: try IP sweep since mDNS failed
                Log.i(TAG, "mDNS failed (error $errorCode) — falling back to IP sweep")
                startIpSweep()
            }

            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.e(TAG, "Stop discovery failed for $serviceType, error=$errorCode")
            }
        }

        // Kick off discovery
        try {
            nsdManager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discoveryListener!!)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start discovery", e)
            clearTimeout()
            dispatchResult(Result.Error("Failed to start discovery: ${e.message}"))
            isActive = false
        }
    }

    /**
     * Fallback discovery: sweep IPs on the local subnet looking for the
     * VirtualMic server's UDP port.  Takes < 3 seconds on a /24 subnet.
     */
    private fun startIpSweep() {
        dispatchResult(Result.Searching)

        val scope = CoroutineScope(Dispatchers.IO)
        scope.launch {
            try {
                val serverAddr = sweepSubnet()
                if (serverAddr != null) {
                    val (host, port) = serverAddr
                    dispatchResult(Result.ServerFound(host, host, port))
                } else {
                    dispatchResult(Result.Timeout)
                }
            } catch (e: Exception) {
                Log.e(TAG, "IP sweep error", e)
                dispatchResult(Result.Error("IP sweep failed: ${e.message}"))
            } finally {
                this@DiscoveryService.isActive = false
            }
        }
    }

    private suspend fun sweepSubnet(): Pair<String, Int>? = withContext(Dispatchers.IO) {
        val localIp = getLocalIpAddress() ?: return@withContext null
        val prefix = localIp.substringBeforeLast(".")
        Log.i(TAG, "Sweeping subnet $prefix.0/24 (fast mode)")

        val socket = DatagramSocket().apply {
            soTimeout = 3000  // total wait for any response
            broadcast = true
        }

        // Try gateway first (.1) and known common DHCP range
        val priorityIps = listOf(1) + (100..150).toList() + (2..99).toList() + (151..254).toList()

        try {
        // Fire-and-forget: send to all IPs quickly, then wait for first response
        for (host in priorityIps) {
            if (!isActive) break
            try {
                val addr = InetAddress.getByName("$prefix.$host")
                // Valid 5-byte heartbeat: type=0x01, seq=0, payload_len=0
                val validProbe = byteArrayOf(0x01, 0x00, 0x00, 0x00, 0x00)
                socket.send(DatagramPacket(validProbe, validProbe.size, addr, 9876))
            } catch (_: Exception) { }
            }
            Log.d(TAG, "Probes sent, waiting for response...")

            // Now wait for a response from any IP
            val buf = ByteArray(64)
            while (isActive) {
                try {
                    val response = DatagramPacket(buf, buf.size)
                    socket.receive(response)
                    val responderIp = response.address.hostAddress ?: continue
                    Log.i(TAG, "Server found via IP sweep: $responderIp")
                    return@withContext Pair(responderIp, 9876)
                } catch (_: java.net.SocketTimeoutException) {
                    break  // no response within 3s
                } catch (_: Exception) {
                    if (!isActive) break
                }
            }
            null
        } finally {
            socket.close()
        }
    }

    private fun getLocalIpAddress(): String? {
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces.hasMoreElements()) {
                val ni = interfaces.nextElement()
                if (!ni.isUp || ni.isLoopback) continue
                val addresses = ni.inetAddresses
                while (addresses.hasMoreElements()) {
                    val addr = addresses.nextElement()
                    if (addr is java.net.Inet4Address && !addr.isLoopbackAddress) {
                        return addr.hostAddress
                    }
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to get local IP", e)
        }
        return null
    }

    /**
     * Stop active mDNS discovery and clean up listeners.
     */
    fun stopDiscovery() {
        if (!isActive) return

        Log.d(TAG, "Stopping discovery")
        isActive = false

        // Release multicast lock
        try {
            multicastLock?.let {
                if (it.isHeld) it.release()
            }
            multicastLock = null
        } catch (e: Exception) {
            Log.e(TAG, "Error releasing multicast lock", e)
        }

        try {
            discoveryListener?.let {
                nsdManager.stopServiceDiscovery(it)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error stopping discovery", e)
        }

        discoveryListener = null
        resolveListener = null
        resultCallback = null
    }

    /**
     * Whether discovery is currently active.
     */
    fun isDiscovering(): Boolean = isActive

    private fun dispatchResult(result: Result) {
        val cb = resultCallback ?: return
        // Ensure callbacks run on the main thread
        if (Looper.myLooper() == Looper.getMainLooper()) {
            cb(result)
        } else {
            mainHandler.post { cb(result) }
        }
    }
}
