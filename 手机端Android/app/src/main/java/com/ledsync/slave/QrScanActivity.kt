package com.ledsync.slave

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.hardware.Camera
import android.os.Build
import android.os.Bundle
import android.os.VibrationEffect
import android.os.Vibrator
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 用后置摄像头扫主控面板上的配网二维码。
 *
 * 为什么不用第三方扫码 SDK：现场是离线环境，能不引框架就不引；这里只依赖
 * zxing-core（纯 Java，无 AndroidX），自己用 Camera 预览 + NV21 解码，
 * 一共百来行，行为完全可控。
 */
class QrScanActivity : Activity(), SurfaceHolder.Callback {

    companion object {
        const val EXTRA_RESULT = "text"
        private const val REQ_CAMERA = 21
        private const val TAG = "QrScan"
    }

    private var camera: Camera? = null
    private var surface: SurfaceView? = null
    private var hintView: TextView? = null
    private val reader = MultiFormatReader()
    private val busy = AtomicBoolean(false)
    private val decoder = Executors.newSingleThreadExecutor()
    @Volatile private var done = false
    private var opened = false
    private var previewW = 1280
    private var previewH = 720

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = Color.parseColor("#08090D")
        window.navigationBarColor = Color.parseColor("#08090D")
        setContentView(buildUi())

        reader.setHints(
            mapOf(
                DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
                DecodeHintType.TRY_HARDER to true
            )
        )

        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA)
        }
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density + 0.5f).toInt()

    private fun buildUi(): FrameLayout {
        val root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor("#08090D")) }

        val sv = SurfaceView(this)
        sv.holder.addCallback(this)
        root.addView(sv, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        surface = sv

        // 取景框：中间一个描边方框，帮助对准
        val box = FrameLayout(this)
        box.background = GradientDrawable().apply {
            setColor(Color.TRANSPARENT)
            cornerRadius = dp(18).toFloat()
            setStroke(dp(2), Color.parseColor("#38F5B0"))
        }
        val boxSize = dp(240)
        val lp = FrameLayout.LayoutParams(boxSize, boxSize).apply { gravity = Gravity.CENTER }
        root.addView(box, lp)

        val top = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(22), dp(60), dp(22), 0)
        }
        top.addView(TextView(this).apply {
            text = "扫码填入服务端地址"
            setTextColor(Color.parseColor("#E8F1F5"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 19f)
            setShadowLayer(4f, 0f, 2f, Color.BLACK)
        })
        top.addView(TextView(this).apply {
            text = "对准主控面板右上角「手机配网」的二维码"
            setTextColor(Color.parseColor("#9FB3C0"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setPadding(0, dp(6), 0, 0)
            setShadowLayer(4f, 0f, 2f, Color.BLACK)
        })
        root.addView(top)

        val hint = TextView(this).apply {
            text = "识别中…"
            setTextColor(Color.parseColor("#38F5B0"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            gravity = Gravity.CENTER
            setPadding(dp(16), dp(10), dp(16), dp(10))
        }
        root.addView(hint, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL; bottomMargin = dp(90) })
        hintView = hint

        val close = TextView(this).apply {
            text = "取消"
            setTextColor(Color.parseColor("#C3CADB"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setPadding(dp(14), dp(8), dp(14), dp(8))
            setOnClickListener { finish() }
        }
        root.addView(close, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { gravity = Gravity.TOP or Gravity.END; topMargin = dp(48); rightMargin = dp(12) })

        return root
    }

    // ---------------- 相机 ----------------

    override fun surfaceCreated(holder: SurfaceHolder) = startCamera(holder)

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {
        camera?.let { cam ->
            try {
                cam.stopPreview()
                cam.setPreviewDisplay(holder)
                cam.startPreview()
            } catch (e: Exception) {
                Log.w(TAG, "重设预览失败", e)
            }
        }
    }

    override fun surfaceDestroyed(holder: SurfaceHolder) = stopCamera()

    private fun startCamera(holder: SurfaceHolder) {
        if (opened) return
        try {
            val cam = Camera.open()
            camera = cam
            val params = cam.parameters
            val size = params.supportedPreviewSizes
                .sortedBy { Math.abs(it.width * it.height - 1280 * 720) }
                .firstOrNull()
            if (size != null) {
                params.setPreviewSize(size.width, size.height)
                previewW = size.width
                previewH = size.height
            }
            params.previewFormat = android.graphics.ImageFormat.NV21
            if (params.supportedFocusModes?.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE) == true) {
                params.focusMode = Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE
            }
            cam.parameters = params
            cam.setDisplayOrientation(90)
            cam.setPreviewDisplay(holder)
            cam.setPreviewCallback { data, _ -> onFrame(data, previewW, previewH) }
            cam.startPreview()
            opened = true
            hintView?.text = "识别中…"
        } catch (e: Exception) {
            Log.w(TAG, "打开相机失败", e)
            hintView?.text = "相机被占用：先停止节拍（关掉手电筒）再扫"
        }
    }

    private fun stopCamera() {
        val cam = camera ?: return
        try {
            cam.setPreviewCallback(null)
            cam.stopPreview()
        } catch (_: Exception) {
        }
        cam.release()
        camera = null
        opened = false
    }

    private fun onFrame(data: ByteArray, width: Int, height: Int) {
        if (done || !busy.compareAndSet(false, true)) return
        val copy = data.clone()
        decoder.execute {
            try {
                val source = PlanarYUVLuminanceSource(copy, width, height, 0, 0, width, height, false)
                val bitmap = BinaryBitmap(HybridBinarizer(source))
                val result = reader.decodeWithState(bitmap)
                val text = result.text
                if (!text.isNullOrBlank()) onDecoded(text)
                reader.reset()
            } catch (e: NotFoundException) {
                // 没找到二维码，继续下一帧
            } catch (e: Exception) {
                Log.w(TAG, "解码异常", e)
            } finally {
                busy.set(false)
            }
        }
    }

    private fun onDecoded(text: String) {
        if (done) return
        done = true
        runOnUiThread {
            try {
                val v = getSystemService(VIBRATOR_SERVICE) as Vibrator
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    v.vibrate(VibrationEffect.createOneShot(60, VibrationEffect.DEFAULT_AMPLITUDE))
                } else {
                    @Suppress("DEPRECATION")
                    v.vibrate(60)
                }
            } catch (_: Exception) {
            }
            hintView?.text = "已识别"
            stopCamera()
            setResult(RESULT_OK, Intent().putExtra(EXTRA_RESULT, text))
            finish()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_CAMERA &&
            (grantResults.isEmpty() || grantResults[0] != PackageManager.PERMISSION_GRANTED)
        ) {
            Toast.makeText(this, "需要相机权限才能扫码，也可以手动输入地址", Toast.LENGTH_LONG).show()
            finish()
        }
    }

    override fun onPause() {
        super.onPause()
        stopCamera()
    }

    override fun onDestroy() {
        super.onDestroy()
        decoder.shutdownNow()
        stopCamera()
    }
}