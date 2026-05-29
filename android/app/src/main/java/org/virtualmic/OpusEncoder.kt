/*
 * VirtualMic Android Client — Opus Encoder (MediaCodec).
 *
 * Uses Android's built-in Opus encoder via MediaCodec (API 29+).
 * Encodes raw PCM frames (48000 Hz, mono) to Opus packets at 32 kbps.
 *
 * Falls back to PCM passthrough on older devices (API < 29).
 */
package org.virtualmic

import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Log
import java.nio.ByteBuffer
import java.nio.ByteOrder

class OpusEncoder(
    private val sampleRate: Int = SAMPLE_RATE,
    private val channels: Int = CHANNELS,
    private val frameSize: Int = FRAME_SAMPLES
) {
    companion object {
        private const val TAG = "OpusEncoder"
        const val SAMPLE_RATE: Int = 48000
        const val CHANNELS: Int = 1
        const val BITRATE: Int = 32000
        const val FRAME_SAMPLES: Int = 960
        const val MIME_OPUS = "audio/opus"
    }

    private var codec: MediaCodec? = null
    private var codecAvailable: Boolean = false

    init {
        // Try MediaCodec Opus (API 29+)
        codecAvailable = try {
            codec = MediaCodec.createEncoderByType(MIME_OPUS)
            val format = MediaFormat.createAudioFormat(MIME_OPUS, sampleRate, channels)
            format.setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
            format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, frameSize * 2)
            codec!!.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec!!.start()
            Log.i(TAG, "MediaCodec Opus encoder started — bitrate=${BITRATE}")
            true
        } catch (e: Exception) {
            Log.w(TAG, "MediaCodec Opus not available (${e.message}), using PCM passthrough")
            codec = null
            false
        }
    }

    fun encode(pcm: ShortArray): ByteArray {
        if (codecAvailable && codec != null) {
            return encodeWithCodec(pcm)
        }
        return passthroughEncode(pcm)
    }

    /**
     * Encode using MediaCodec Opus.  Returns a compressed Opus packet (40-80 bytes).
     */
    private fun encodeWithCodec(pcm: ShortArray): ByteArray {
        val c = codec ?: return passthroughEncode(pcm)

        try {
            // Feed PCM input
            val inputIndex = c.dequeueInputBuffer(5000)
            if (inputIndex < 0) return ByteArray(0)

            val inputBuffer = c.getInputBuffer(inputIndex) ?: return ByteArray(0)
            inputBuffer.clear()
            inputBuffer.order(ByteOrder.LITTLE_ENDIAN)
            val shortBuf = inputBuffer.asShortBuffer()
            shortBuf.put(pcm, 0, pcm.size.coerceAtMost(frameSize))
            c.queueInputBuffer(inputIndex, 0, pcm.size * 2, 0, 0)

            // Get encoded output
            val info = MediaCodec.BufferInfo()
            val outputIndex = c.dequeueOutputBuffer(info, 5000)
            if (outputIndex < 0) return ByteArray(0)

            val outputBuffer = c.getOutputBuffer(outputIndex) ?: return ByteArray(0)
            val encoded = ByteArray(info.size)
            outputBuffer.get(encoded)
            c.releaseOutputBuffer(outputIndex, false)

            return encoded
        } catch (e: Exception) {
            Log.e(TAG, "Opus encode failed: ${e.message}", e)
            return passthroughEncode(pcm)
        }
    }

    fun close() {
        try {
            codec?.stop()
            codec?.release()
            codec = null
            Log.d(TAG, "MediaCodec encoder released")
        } catch (e: Exception) {
            Log.e(TAG, "Error releasing codec", e)
        }
    }

    /**
     * Fallback: uncompressed PCM passthrough (1920 bytes per frame).
     */
    private fun passthroughEncode(pcm: ShortArray): ByteArray {
        val count = pcm.size.coerceAtMost(frameSize)
        val buffer = ByteBuffer.allocate(count * 2).order(ByteOrder.LITTLE_ENDIAN)
        for (i in 0 until count) {
            buffer.putShort(pcm[i])
        }
        return buffer.array()
    }
}
