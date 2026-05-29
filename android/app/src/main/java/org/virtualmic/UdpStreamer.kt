/*
 * VirtualMic Android Client — UDP Audio Streamer.
 *
 * Sends encoded audio packets to the server's UDP port, wrapping each packet
 * with the 5-byte protocol header:
 *
 *   Byte 0:    type (0x00=audio, 0x01=heartbeat)
 *   Bytes 1-2: sequence number (uint16, big-endian)
 *   Bytes 3-4: payload length  (uint16, big-endian)
 *   Bytes 5+:  payload bytes
 *
 * Also sends periodic heartbeat packets (type 0x01) every 5 seconds to
 * maintain the server connection (REQ-PRO-02).
 */
package org.virtualmic

import android.util.Log
import kotlinx.coroutines.*
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicInteger

class UdpStreamer(
    private val host: String,
    private val port: Int
) {
    companion object {
        private const val TAG = "UdpStreamer"

        // Protocol header constants
        const val TYPE_AUDIO: Byte = 0x00
        const val TYPE_HEARTBEAT: Byte = 0x01

        // Header size: 1 (type) + 2 (seq) + 2 (length) = 5 bytes
        const val HEADER_SIZE: Int = 5

        // Heartbeat interval per REQ-PRO-02
        const val HEARTBEAT_INTERVAL_MS: Long = 5000L

        // Max payload size for a single packet (Opus max for 20ms frame)
        const val MAX_PAYLOAD_SIZE: Int = 512

        // Sequence number wraps at 65535 (uint16 max)
        const val SEQ_WRAP: Int = 65536
    }

    private var socket: DatagramSocket? = null
    private var address: InetAddress? = null

    private val sequenceNumber = AtomicInteger(0)

    private val streamerScope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private var heartbeatJob: Job? = null

    /**
     * Open the UDP socket and start the heartbeat timer.
     *
     * Must be called before [send].
     */
    fun start() {
        try {
            address = InetAddress.getByName(host)
            socket = DatagramSocket()
            Log.d(TAG, "UDP socket opened → $host:$port")
        } catch (e: Exception) {
            Log.e(TAG, "Failed to create UDP socket for $host:$port", e)
            throw e
        }

        // Start heartbeat coroutine
        heartbeatJob = streamerScope.launch {
            while (isActive) {
                try {
                    sendHeartbeat()
                } catch (e: Exception) {
                    Log.e(TAG, "Heartbeat send failed", e)
                }
                delay(HEARTBEAT_INTERVAL_MS)
            }
        }
    }

    /**
     * Send an encoded audio frame to the server.
     *
     * Wraps [audioData] with the 5-byte protocol header:
     *   type seq_hi seq_lo len_hi len_lo audioData...
     *
     * @param audioData  Encoded audio bytes (Opus frame or PCM fallback).
     */
    fun send(audioData: ByteArray) {
        val s = socket ?: run {
            Log.e(TAG, "Socket not initialized, cannot send")
            return
        }
        val addr = address ?: run {
            Log.e(TAG, "Address not resolved, cannot send")
            return
        }

        try {
            val seq = sequenceNumber.getAndIncrement() and 0xFFFF // wrap at 65535

            val packet = buildPacket(TYPE_AUDIO, seq, audioData)
            s.send(DatagramPacket(packet, packet.size, addr, port))
        } catch (e: Exception) {
            Log.e(TAG, "Send failed", e)
        }
    }

    /**
     * Send a heartbeat packet (type=0x01, no payload) to the server.
     * Keeps the server connection alive per REQ-PRO-02.
     */
    private fun sendHeartbeat() {
        val s = socket ?: return
        val addr = address ?: return

        try {
            val packet = buildPacket(TYPE_HEARTBEAT, 0, ByteArray(0))
            s.send(DatagramPacket(packet, packet.size, addr, port))
        } catch (e: Exception) {
            Log.e(TAG, "Heartbeat send failed", e)
        }
    }

    /**
     * Build a protocol-compliant packet with the 5-byte header.
     *
     * Byte 0:    type (0x00=audio, 0x01=heartbeat)
     * Bytes 1-2: sequence number (uint16, big-endian)
     * Bytes 3-4: payload length (uint16, big-endian)
     * Bytes 5+:  payload bytes
     */
    private fun buildPacket(type: Byte, seq: Int, payload: ByteArray): ByteArray {
        val payloadLen = payload.size.coerceAtMost(MAX_PAYLOAD_SIZE)
        val packet = ByteBuffer.allocate(HEADER_SIZE + payloadLen)
            .order(ByteOrder.BIG_ENDIAN)

        packet.put(type)               // type
        packet.putShort(seq.toShort()) // sequence number (uint16)
        packet.putShort(payloadLen.toShort()) // payload length (uint16)
        packet.put(payload, 0, payloadLen)    // payload

        return packet.array()
    }

    /**
     * Close the UDP socket and stop the heartbeat timer.
     */
    fun close() {
        Log.d(TAG, "Closing UDP streamer")
        heartbeatJob?.cancel()
        heartbeatJob = null
        streamerScope.cancel()

        try {
            socket?.close()
        } catch (e: Exception) {
            Log.e(TAG, "Error closing socket", e)
        }
        socket = null
        address = null

        Log.d(TAG, "UDP streamer closed")
    }
}
