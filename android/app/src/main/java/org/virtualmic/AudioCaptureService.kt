/*
 * VirtualMic Android Client — Audio Capture Foreground Service.
 *
 * Captures audio from the device microphone via AudioRecord at 48000 Hz mono,
 * encodes each 20ms (960-sample) frame with OpusEncoder, and streams encoded
 * packets to the server via UdpStreamer.
 *
 * Runs as a foreground service with a persistent notification showing
 * "Transmitting to VirtualMic".
 */
package org.virtualmic

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Binder
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.*

class AudioCaptureService : Service() {

    companion object {
        private const val TAG = "AudioCaptureService"

        const val CHANNEL_ID: String = "virtualmic_channel"
        const val NOTIFICATION_ID: Int = 1

        // Intent actions
        const val ACTION_START = "org.virtualmic.action.START_CAPTURE"
        const val ACTION_STOP = "org.virtualmic.action.STOP_CAPTURE"
        const val ACTION_STOP_FROM_NOTIFICATION = "org.virtualmic.action.STOP_FROM_NOTIFICATION"

        // Intent extras
        const val EXTRA_SERVER_HOST = "server_host"
        const val EXTRA_SERVER_PORT = "server_port"

        // Audio configuration (REQ-AND-02)
        const val SAMPLE_RATE: Int = 48000
        const val CHANNEL_CONFIG: Int = AudioFormat.CHANNEL_IN_MONO
        const val AUDIO_FORMAT: Int = AudioFormat.ENCODING_PCM_16BIT
        const val FRAME_SAMPLES: Int = 960  // 20ms at 48000Hz
    }

    private val binder = LocalBinder()

    private var audioRecord: AudioRecord? = null
    private var opusEncoder: OpusEncoder? = null
    private var udpStreamer: UdpStreamer? = null

    private val serviceScope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private var captureJob: Job? = null
    @Volatile private var captureActive = false

    // Exposed for MainActivity to read audio level
    @Volatile
    var currentAmplitude: Float = 0f
        private set

    inner class LocalBinder : Binder() {
        fun getService(): AudioCaptureService = this@AudioCaptureService
    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onCreate() {
        super.onCreate()
        Log.d(TAG, "Service created")
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val host = intent.getStringExtra(EXTRA_SERVER_HOST)
                val port = intent.getIntExtra(EXTRA_SERVER_PORT, 9876)
                if (host != null) {
                    // Show notification on main thread FIRST (mandatory)
                    startForeground(NOTIFICATION_ID, buildNotification("Starting VirtualMic..."))
                    // Do heavy setup async
                    serviceScope.launch {
                        startCaptureAsync(host, port)
                    }
                } else {
                    Log.e(TAG, "Missing EXTRA_SERVER_HOST in start intent")
                    stopSelf()
                }
            }
            ACTION_STOP, ACTION_STOP_FROM_NOTIFICATION -> {
                Log.d(TAG, "Stop action received")
                stopCapture()
                stopSelf()
            }
            else -> {
                Log.w(TAG, "Unknown action: ${intent?.action}")
            }
        }
        return START_NOT_STICKY
    }

    // ── Capture ──────────────────────────────────────────────────────────

    private suspend fun startCaptureAsync(host: String, port: Int) = withContext(Dispatchers.IO) {
        Log.d(TAG, "Starting capture to $host:$port")
        captureActive = true

        // Initialize AudioRecord
        try {
            val bufferSize = AudioRecord.getMinBufferSize(
                SAMPLE_RATE, CHANNEL_CONFIG, AUDIO_FORMAT
            )
            if (bufferSize == AudioRecord.ERROR || bufferSize == AudioRecord.ERROR_BAD_VALUE) {
                Log.e(TAG, "Invalid AudioRecord buffer size")
                stopSelf()
                return@withContext
            }
            audioRecord = AudioRecord(
                MediaRecorder.AudioSource.MIC,
                SAMPLE_RATE, CHANNEL_CONFIG, AUDIO_FORMAT,
                bufferSize * 2
            )
            if (audioRecord?.state != AudioRecord.STATE_INITIALIZED) {
                Log.e(TAG, "AudioRecord failed to initialize")
                stopSelf()
                return@withContext
            }
            audioRecord?.startRecording()
            Log.i(TAG, "AudioRecord started, buffer=$bufferSize")
        } catch (e: SecurityException) {
            Log.e(TAG, "No RECORD_AUDIO permission", e)
            stopSelf()
            return@withContext
        } catch (e: Exception) {
            Log.e(TAG, "AudioRecord setup failed", e)
            stopSelf()
            return@withContext
        }

        opusEncoder = OpusEncoder(SAMPLE_RATE, 1, FRAME_SAMPLES)
        udpStreamer = UdpStreamer(host, port).also { it.start() }
        Log.i(TAG, "Encoder and streamer ready — starting capture loop")

        // Update notification
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIFICATION_ID, buildNotification("Transmitting to VirtualMic"))

        // Start capture loop
        captureJob = serviceScope.launch {
            captureLoop()
        }
    }

    private suspend fun captureLoop() {
        val record = audioRecord ?: return
        val encoder = opusEncoder ?: return
        val streamer = udpStreamer ?: return

        val pcmBuffer = ShortArray(FRAME_SAMPLES)
        var samplesRead: Int

        Log.d(TAG, "Capture loop started")
        var loopCount = 0

        while (captureActive) {
            try {
                samplesRead = record.read(pcmBuffer, 0, FRAME_SAMPLES)

                if (samplesRead > 0) {
                    if (loopCount % 50 == 0) {
                        Log.i(TAG, "Capturing audio: $samplesRead samples, amplitude=$currentAmplitude")
                    }
                    loopCount++
                    // Calculate amplitude for UI
                    var sumSq = 0L
                    for (i in 0 until samplesRead) {
                        val s = pcmBuffer[i].toLong()
                        sumSq += s * s
                    }
                    currentAmplitude = kotlin.math.sqrt(sumSq.toDouble() / samplesRead).toFloat()

                    // Encode and send (always 960 samples, pad if short)
                    try {
                        val frame = if (samplesRead == FRAME_SAMPLES) pcmBuffer
                                    else pcmBuffer.copyOf(FRAME_SAMPLES)  // pad with zeros
                        val encoded = encoder.encode(frame)
                        streamer.send(encoded)
                    } catch (e: Exception) {
                        Log.e(TAG, "Encode/send error", e)
                    }
                } else if (samplesRead == AudioRecord.ERROR_INVALID_OPERATION) {
                    Log.e(TAG, "AudioRecord ERROR_INVALID_OPERATION")
                } else if (samplesRead == AudioRecord.ERROR_BAD_VALUE) {
                    Log.e(TAG, "AudioRecord ERROR_BAD_VALUE")
                }
            } catch (e: Exception) {
                if (captureActive) {
                    Log.e(TAG, "Capture loop error", e)
                }
            }
        }

        Log.d(TAG, "Capture loop ended")
    }

    // ── Teardown ─────────────────────────────────────────────────────────

    private fun stopCapture() {
        Log.d(TAG, "Stopping capture")
        captureActive = false

        captureJob?.cancel()
        captureJob = null

        try {
            audioRecord?.let {
                it.stop()
                it.release()
            }
            audioRecord = null
        } catch (e: Exception) {
            Log.e(TAG, "Error releasing AudioRecord", e)
        }

        try {
            opusEncoder?.close()
        } catch (e: Exception) {
            Log.e(TAG, "Error closing OpusEncoder", e)
        }
        opusEncoder = null

        try {
            udpStreamer?.close()
        } catch (e: Exception) {
            Log.e(TAG, "Error closing UdpStreamer", e)
        }
        udpStreamer = null

        currentAmplitude = 0f
    }

    override fun onDestroy() {
        Log.d(TAG, "Service destroying")
        stopCapture()
        serviceScope.cancel()
        super.onDestroy()
    }

    // ── Notification ─────────────────────────────────────────────────────

    private fun createNotificationChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Streaming",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "Shown while transmitting audio to VirtualMic"
            setShowBadge(false)
        }

        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(text: String): Notification {
        val stopIntent = Intent(this, AudioCaptureService::class.java).apply {
            action = ACTION_STOP_FROM_NOTIFICATION
        }
        val stopPendingIntent = PendingIntent.getService(
            this, 0, stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("VirtualMic")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .addAction(android.R.drawable.ic_media_pause, "Stop", stopPendingIntent)
            .build()
    }
}
