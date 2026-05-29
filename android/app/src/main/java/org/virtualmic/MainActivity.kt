/*
 * VirtualMic Android Client — Main Activity.
 *
 * Single-activity UI that displays:
 *   - Connection status (disconnected / searching / connected with hostname)
 *   - Connect / Disconnect button
 *   - Audio level indicator (ProgressBar)
 *
 * Flow:
 *   1. On "Connect": request RECORD_AUDIO permission → start DiscoveryService
 *      → on server found → start AudioCaptureService (which starts UDP streaming)
 *   2. On "Disconnect": stop AudioCaptureService, stop DiscoveryService
 *   3. Auto-connect: starts discovery on app open
 */
package org.virtualmic

import android.Manifest
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.util.Log
import android.widget.Button
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.*

class MainActivity : AppCompatActivity() {

    companion object {
        private const val TAG = "MainActivity"
        private const val PERMISSION_REQUEST_RECORD_AUDIO = 100
    }

    // ── UI references ────────────────────────────────────────────────────

    private lateinit var titleText: TextView
    private lateinit var statusText: TextView
    private lateinit var audioLevelBar: ProgressBar
    private lateinit var connectButton: Button

    // ── State ────────────────────────────────────────────────────────────

    private enum class ConnectionState {
        DISCONNECTED, SEARCHING, CONNECTED
    }

    private var connectionState = ConnectionState.DISCONNECTED
    private var serverHostname: String? = null  // mDNS service name
    private var serverHost: String? = null      // IP address
    private var serverPort: Int = 9876

    private val mainScope = CoroutineScope(Dispatchers.Main + SupervisorJob())

    private var discoveryService: DiscoveryService? = null
    private var captureService: AudioCaptureService? = null

    // Polling for audio level updates
    private var levelPollJob: Job? = null

    // Track whether discovery was stopped intentionally (vs error/timeout)
    private var discoveryIntentionalStop = false

    // ── Lifecycle ────────────────────────────────────────────────────────

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        // Bind views
        titleText = findViewById(R.id.title_text)
        statusText = findViewById(R.id.status_text)
        audioLevelBar = findViewById(R.id.audio_level_bar)
        connectButton = findViewById(R.id.connect_button)

        // Initial UI state
        updateUI()

        connectButton.setOnClickListener {
            when (connectionState) {
                ConnectionState.DISCONNECTED -> onConnectClicked()
                ConnectionState.CONNECTED, ConnectionState.SEARCHING -> onDisconnectClicked()
            }
        }

        // Auto-start discovery on app open
        startDiscovery()
    }

    override fun onDestroy() {
        super.onDestroy()
        Log.d(TAG, "Activity destroying, cleaning up")
        onDisconnectClicked()
        mainScope.cancel()
    }

    // ── Connect flow ─────────────────────────────────────────────────────

    private fun onConnectClicked() {
        Log.d(TAG, "Connect button clicked")

        if (!hasRecordAudioPermission()) {
            requestRecordAudioPermission()
        } else {
            startDiscovery()
        }
    }

    private fun startDiscovery() {
        setConnectionState(ConnectionState.SEARCHING)
        updateStatusText(getString(R.string.status_searching))
        discoveryIntentionalStop = false

        discoveryService = DiscoveryService(this).also { ds ->
            ds.startDiscovery { result ->
                // Callback already delivered on main thread by DiscoveryService
                handleDiscoveryResult(ds, result)
            }
        }
    }

    private fun handleDiscoveryResult(service: DiscoveryService, result: DiscoveryService.Result) {
        when (result) {
            is DiscoveryService.Result.Searching -> {
                Log.d(TAG, "Searching for VirtualMic server...")
            }
            is DiscoveryService.Result.ServerFound -> {
                Log.d(TAG, "Server found: ${result.hostname} → ${result.host}:${result.port}")
                serverHostname = result.hostname
                serverHost = result.host
                serverPort = result.port

                // Server found — stop discovery, start capture
                discoveryIntentionalStop = true
                service.stopDiscovery()
                startAudioCapture(result.host, result.port)
            }
            is DiscoveryService.Result.Timeout -> {
                Log.d(TAG, "Discovery timed out — no servers found")
                setConnectionState(ConnectionState.DISCONNECTED)
                updateStatusText(getString(R.string.status_not_found))
            }
            is DiscoveryService.Result.ServerLost -> {
                Log.d(TAG, "Server lost: ${result.hostname}")
                // If we were connected to this server, disconnect
                if (serverHostname == result.hostname) {
                    onDisconnectClicked()
                }
            }
            is DiscoveryService.Result.Stopped -> {
                Log.d(TAG, "Discovery stopped")
                if (!discoveryIntentionalStop) {
                    setConnectionState(ConnectionState.DISCONNECTED)
                    updateStatusText(getString(R.string.status_disconnected))
                }
            }
            is DiscoveryService.Result.Error -> {
                Log.e(TAG, "Discovery error: ${result.message}")
                setConnectionState(ConnectionState.DISCONNECTED)
                updateStatusText(getString(R.string.status_error, result.message))
            }
        }
    }

    // ── Audio capture ────────────────────────────────────────────────────

    private val captureServiceConnection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            Log.d(TAG, "AudioCaptureService connected")
            val localBinder = binder as? AudioCaptureService.LocalBinder
            captureService = localBinder?.getService()
            setConnectionState(ConnectionState.CONNECTED)
            updateStatusText(getString(R.string.status_connected, serverHostname ?: serverHost ?: "server"))
            startLevelPolling()
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            Log.d(TAG, "AudioCaptureService disconnected")
            captureService = null
            stopLevelPolling()
        }
    }

    private fun startAudioCapture(host: String, port: Int) {
        val intent = Intent(this, AudioCaptureService::class.java).apply {
            action = AudioCaptureService.ACTION_START
            putExtra(AudioCaptureService.EXTRA_SERVER_HOST, host)
            putExtra(AudioCaptureService.EXTRA_SERVER_PORT, port)
        }

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent)
            } else {
                startService(intent)
            }

            // Bind to monitor audio level
            bindService(
                Intent(this, AudioCaptureService::class.java),
                captureServiceConnection,
                Context.BIND_AUTO_CREATE
            )
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start AudioCaptureService", e)
            Toast.makeText(this, R.string.permission_mic_rationale, Toast.LENGTH_SHORT).show()
            setConnectionState(ConnectionState.DISCONNECTED)
            updateStatusText(getString(R.string.status_error, e.message ?: "Unknown error"))
        }
    }

    private fun stopAudioCapture() {
        stopLevelPolling()

        try {
            unbindService(captureServiceConnection)
        } catch (e: Exception) {
            // Already unbound — ignore
        }
        captureService = null

        try {
            val stopIntent = Intent(this, AudioCaptureService::class.java).apply {
                action = AudioCaptureService.ACTION_STOP
            }
            startService(stopIntent)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to stop AudioCaptureService", e)
        }
    }

    // ── Disconnect flow ──────────────────────────────────────────────────

    private fun onDisconnectClicked() {
        Log.d(TAG, "Disconnect clicked")

        discoveryIntentionalStop = true
        stopAudioCapture()

        discoveryService?.stopDiscovery()
        discoveryService = null

        setConnectionState(ConnectionState.DISCONNECTED)
        updateStatusText(getString(R.string.status_disconnected))
        serverHostname = null
        serverHost = null
    }

    // ── Audio level polling ──────────────────────────────────────────────

    private fun startLevelPolling() {
        levelPollJob?.cancel()
        levelPollJob = mainScope.launch {
            while (isActive && connectionState == ConnectionState.CONNECTED) {
                val amplitude = captureService?.currentAmplitude ?: 0f
                val level = (amplitude / Short.MAX_VALUE.toFloat() * 100f)
                    .toInt()
                    .coerceIn(0, 100)
                audioLevelBar.progress = level
                delay(100L) // update 10 times per second
            }
        }
    }

    private fun stopLevelPolling() {
        levelPollJob?.cancel()
        levelPollJob = null
        audioLevelBar.progress = 0
    }

    // ── Permissions ──────────────────────────────────────────────────────

    private fun hasRecordAudioPermission(): Boolean {
        val result = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
        return result == PackageManager.PERMISSION_GRANTED
    }

    private fun requestRecordAudioPermission() {
        if (ActivityCompat.shouldShowRequestPermissionRationale(this, Manifest.permission.RECORD_AUDIO)) {
            Toast.makeText(
                this,
                R.string.permission_mic_rationale,
                Toast.LENGTH_LONG
            ).show()
        }

        ActivityCompat.requestPermissions(
            this,
            arrayOf(Manifest.permission.RECORD_AUDIO),
            PERMISSION_REQUEST_RECORD_AUDIO
        )
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)

        if (requestCode == PERMISSION_REQUEST_RECORD_AUDIO) {
            if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                Log.d(TAG, "RECORD_AUDIO permission granted")
                startDiscovery()
            } else {
                Log.w(TAG, "RECORD_AUDIO permission denied")
                Toast.makeText(
                    this,
                    R.string.permission_mic_denied,
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    // ── UI Helpers ───────────────────────────────────────────────────────

    private fun setConnectionState(state: ConnectionState) {
        connectionState = state
        updateUI()
    }

    private fun updateUI() {
        when (connectionState) {
            ConnectionState.DISCONNECTED -> {
                connectButton.text = getString(R.string.btn_connect)
                connectButton.isEnabled = true
            }
            ConnectionState.SEARCHING -> {
                connectButton.text = getString(R.string.btn_disconnect)
                connectButton.isEnabled = true
            }
            ConnectionState.CONNECTED -> {
                connectButton.text = getString(R.string.btn_disconnect)
                connectButton.isEnabled = true
            }
        }
    }

    private fun updateStatusText(text: String) {
        statusText.text = text
    }
}
