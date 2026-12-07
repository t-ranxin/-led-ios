package com.ledsync.slave.torch

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.os.Build
import android.util.Log

/**
 * 手电筒控制。
 *
 * 亮度分级：
 *   Android 13（API 33）起 CameraManager 提供 turnOnTorchWithStrengthLevel()，
 *   可用档位来自 FLASH_INFO_STRENGTH_MAXIMUM_LEVEL。国产机多数只支持开关，
 *   这里探测不到就自动降级为纯开关模式，并把能力上报给服务端。
 *
 * 读写的都是单次 binder 调用，比开 CameraCaptureSession 延迟低、也更省电。
 */
class TorchController(context: Context) {

    data class Capability(
        val supported: Boolean,
        val brightness: Boolean,
        val maxLevel: Int,
        val reason: String
    )

    private val cm = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager

    @Volatile var cameraId: String? = null
        private set

    @Volatile var maxLevel: Int = 0
        private set

    @Volatile var brightnessSupported: Boolean = false
        private set

    @Volatile var lastError: String? = null
        private set

    @Volatile var isOn: Boolean = false
        private set

    fun probe(): Capability {
        return try {
            var back: String? = null
            var any: String? = null
            for (id in cm.cameraIdList) {
                val c = cm.getCameraCharacteristics(id)
                if (c.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) != true) continue
                if (any == null) any = id
                val facing = c.get(CameraCharacteristics.LENS_FACING)
                if (facing == CameraCharacteristics.LENS_FACING_BACK) {
                    back = id
                    break
                }
            }
            val id = back ?: any
            if (id == null) {
                cameraId = null
                return Capability(false, false, 0, "本机没有可用闪光灯")
            }
            cameraId = id
            var level = 0
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                try {
                    level = cm.getCameraCharacteristics(id)
                        .get(CameraCharacteristics.FLASH_INFO_STRENGTH_MAXIMUM_LEVEL) ?: 0
                } catch (e: Exception) {
                    level = 0
                }
            }
            maxLevel = level
            // 只有 0/1 档等于不能调亮度
            brightnessSupported = level > 1
            Capability(true, brightnessSupported, level, if (brightnessSupported) "支持 $level 档亮度" else "仅支持开关")
        } catch (e: Exception) {
            lastError = e.message
            Log.w(TAG, "探测闪光灯失败", e)
            Capability(false, false, 0, e.message ?: "探测失败")
        }
    }

    /** level: 0-100 的百分比；0 视为关灯。 */
    fun turnOn(level: Int) {
        val id = cameraId ?: return
        if (level <= 0) {
            turnOff()
            return
        }
        try {
            if (brightnessSupported && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                val strength = (1 + Math.round(level / 100f * (maxLevel - 1)))
                    .coerceIn(1, maxLevel)
                cm.turnOnTorchWithStrengthLevel(id, strength)
            } else {
                cm.setTorchMode(id, true)
            }
            isOn = true
            lastError = null
        } catch (e: Exception) {
            isOn = false
            lastError = e.message
            Log.w(TAG, "开灯失败: ${e.message}")
        }
    }

    fun turnOff() {
        val id = cameraId ?: return
        if (!isOn) return
        try {
            cm.setTorchMode(id, false)
        } catch (e: Exception) {
            lastError = e.message
        }
        isOn = false
    }

    fun model(): String = "${Build.MANUFACTURER} ${Build.MODEL}".trim()

    companion object {
        private const val TAG = "Torch"
    }
}