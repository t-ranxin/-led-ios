package com.ledsync.slave

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

/**
 * 从机界面：填地址 → 连接 → 看状态。
 * 故意做得很薄，没有任何效果/节拍设置项——那都属于主控。
 */
class MainActivity : Activity(), Bus.Listener {

    private val bg = Color.parseColor("#0B0F14")
    private val cardBg = Color.parseColor("#141A22")
    private val stroke = Color.parseColor("#223040")
    private val textMain = Color.parseColor("#E8F1F5")
    private val textSub = Color.parseColor("#8A9BA8")
    private val accent = Color.parseColor("#38F5B0")
    private val warn = Color.parseColor("#FFB020")

    private lateinit var prefs: SharedPreferences
    private lateinit var hostInput: EditText
    private lateinit var portInput: EditText
    private lateinit var idInput: EditText
    private lateinit var nameInput: EditText
    private lateinit var connectBtn: Button
    private lateinit var disconnectBtn: Button
    private lateinit var connValue: TextView
    private lateinit var clockValue: TextView
    private lateinit var torchValue: TextView
    private lateinit var showValue: TextView
    private lateinit var countValue: TextView
    private lateinit var queueValue: TextView
    private lateinit var errValue: TextView
    private lateinit var logView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("ledsync", MODE_PRIVATE)
        window.statusBarColor = bg
        window.navigationBarColor = bg
        setContentView(buildUi())
    }

    override fun onStart() {
        super.onStart()
        Bus.addListener(this)
    }

    override fun onStop() {
        super.onStop()
        Bus.removeListener(this)
    }

    // ---------------- UI ----------------

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density + 0.5f).toInt()

    private fun buildUi(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(bg)
            setPadding(dp(16), dp(20), dp(16), dp(28))
        }

        root.addView(TextView(this).apply {
            text = getString(R.string.app_name)
            setTextColor(accent)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 24f)
            typeface = Typeface.DEFAULT_BOLD
        })
        root.addView(TextView(this).apply {
            text = "只执行服务端下发的时序 · 不含任何效果算法"
            setTextColor(textSub)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setPadding(0, dp(4), 0, dp(16))
        })

        root.addView(buildConnectCard())
        root.addView(buildStatusCard())
        root.addView(buildAdaptCard())
        root.addView(buildLogCard())

        val scroll = ScrollView(this).apply {
            setBackgroundColor(bg)
            isFillViewport = true
            addView(root)
        }
        return scroll
    }

    private fun newCard(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        background = GradientDrawable().apply {
            setColor(cardBg)
            cornerRadius = dp(16).toFloat()
            setStroke(dp(1), stroke)
        }
        setPadding(dp(14), dp(14), dp(14), dp(14))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { bottomMargin = dp(12) }
    }

    private fun cardTitle(t: String): TextView = TextView(this).apply {
        text = t
        setTextColor(textMain)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        typeface = Typeface.DEFAULT_BOLD
        setPadding(0, 0, 0, dp(10))
    }

    private fun newInput(hint: String, value: String, inputType: Int, weight: Float): EditText {
        return EditText(this).apply {
            this.hint = hint
            setText(value)
            this.inputType = inputType
            setTextColor(textMain)
            setHintTextColor(Color.parseColor("#5A6B78"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            setSingleLine(true)
            background = GradientDrawable().apply {
                setColor(Color.parseColor("#0F151C"))
                cornerRadius = dp(10).toFloat()
                setStroke(dp(1), stroke)
            }
            setPadding(dp(10), dp(9), dp(10), dp(9))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight)
                .apply { rightMargin = dp(8) }
        }
    }

    private fun newButton(text: String, primary: Boolean): Button {
        return Button(this).apply {
            this.text = text
            isAllCaps = false
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            setTextColor(if (primary) Color.parseColor("#062018") else textMain)
            background = GradientDrawable().apply {
                setColor(if (primary) accent else Color.parseColor("#1B2530"))
                cornerRadius = dp(12).toFloat()
                if (!primary) setStroke(dp(1), stroke)
            }
            stateListAnimator = null
            layoutParams = LinearLayout.LayoutParams(0, dp(46), 1f).apply { rightMargin = dp(8) }
        }
    }

    private fun buildConnectCard(): LinearLayout {
        val card = newCard()
        card.addView(cardTitle("连接主控"))

        val row1 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        hostInput = newInput(
            "服务端 IP（如 192.168.1.13）",
            prefs.getString("host", "") ?: "",
            InputType.TYPE_CLASS_TEXT, 2.2f
        )
        portInput = newInput(
            "端口",
            prefs.getString("port", "8765") ?: "8765",
            InputType.TYPE_CLASS_NUMBER, 1f
        )
        portInput.layoutParams = (portInput.layoutParams as LinearLayout.LayoutParams).apply { rightMargin = 0 }
        row1.addView(hostInput)
        row1.addView(portInput)
        card.addView(row1)

        val row2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, dp(12))
        }
        idInput = newInput(
            "设备编号（如 A01）",
            prefs.getString("deviceId", defaultDeviceId()) ?: defaultDeviceId(),
            InputType.TYPE_CLASS_TEXT, 1f
        )
        nameInput = newInput(
            "备注名（可空）",
            prefs.getString("deviceName", "") ?: "",
            InputType.TYPE_CLASS_TEXT, 1f
        )
        nameInput.layoutParams = (nameInput.layoutParams as LinearLayout.LayoutParams).apply { rightMargin = 0 }
        row2.addView(idInput)
        row2.addView(nameInput)
        card.addView(row2)

        val row3 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        connectBtn = newButton("连接并运行", true)
        disconnectBtn = newButton("断开", false)
        disconnectBtn.layoutParams = (disconnectBtn.layoutParams as LinearLayout.LayoutParams).apply { rightMargin = 0 }
        connectBtn.setOnClickListener { connect() }
        disconnectBtn.setOnClickListener { disconnect() }
        row3.addView(connectBtn)
        row3.addView(disconnectBtn)
        card.addView(row3)

        val row4 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(8), 0, 0)
        }
        val scanBtn = newButton("扫码填入", false).apply {
            setOnClickListener { startScan() }
        }
        val findBtn = newButton("自动发现", false).apply {
            setOnClickListener { discover() }
            layoutParams = (layoutParams as LinearLayout.LayoutParams).apply { rightMargin = 0 }
        }
        row4.addView(scanBtn)
        row4.addView(findBtn)
        card.addView(row4)

        card.addView(TextView(this).apply {
            text = "提示：编号必须与主控矩阵里的编号一致；同一编号重复接入会把旧连接踢掉。"
            setTextColor(textSub)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            setPadding(0, dp(10), 0, 0)
        })
        return card
    }

    private fun statusRow(label: String): Pair<LinearLayout, TextView> {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(6), 0, dp(6))
        }
        val l = TextView(this).apply {
            text = label
            setTextColor(textSub)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        val v = TextView(this).apply {
            text = "—"
            setTextColor(textMain)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            gravity = Gravity.END
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.6f)
        }
        row.addView(l)
        row.addView(v)
        return row to v
    }

    private fun buildStatusCard(): LinearLayout {
        val card = newCard()
        card.addView(cardTitle("运行状态"))

        statusRow("主控连接").let { card.addView(it.first); connValue = it.second }
        statusRow("时钟校准").let { card.addView(it.first); clockValue = it.second }
        statusRow("闪光灯").let { card.addView(it.first); torchValue = it.second }
        statusRow("当前节目").let { card.addView(it.first); showValue = it.second }
        statusRow("已闪 / 预演跳过").let { card.addView(it.first); countValue = it.second }
        statusRow("待执行 / 丢弃").let { card.addView(it.first); queueValue = it.second }
        statusRow("平均误差 / 补偿").let { card.addView(it.first); errValue = it.second }
        return card
    }

    private fun buildAdaptCard(): LinearLayout {
        val card = newCard()
        card.addView(cardTitle("小米适配"))

        card.addView(TextView(this).apply {
            text = "息屏后系统会停掉后台网络和定时器。点「免电池优化」把 App 加进省电白名单，再允许自启动、锁定后台，三件都做才稳。"
            setTextColor(textSub)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
        })

        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(12), 0, dp(8))
        }
        val b1 = newButton("应用详情", false).apply {
            setOnClickListener { safeStart(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))) }
        }
        val b2 = newButton("免电池优化", false).apply {
            setOnClickListener {
                val pm = getSystemService(POWER_SERVICE) as android.os.PowerManager
                if (pm.isIgnoringBatteryOptimizations(packageName)) {
                    Toast.makeText(this@MainActivity, "已在省电白名单里", Toast.LENGTH_SHORT).show()
                } else if (!safeStart(
                        Intent(
                            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                            Uri.parse("package:$packageName")
                        )
                    )
                ) {
                    safeStart(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                }
            }
        }
        b2.layoutParams = (b2.layoutParams as LinearLayout.LayoutParams).apply { rightMargin = 0 }
        row.addView(b1)
        row.addView(b2)
        card.addView(row)

        val switchRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(6), 0, 0)
        }
        switchRow.addView(TextView(this).apply {
            text = "保持屏幕常亮"
            setTextColor(textMain)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        })
        val sw = Switch(this).apply {
            isChecked = prefs.getBoolean("keepAwake", false)
            setOnCheckedChangeListener { _, checked ->
                prefs.edit().putBoolean("keepAwake", checked).apply()
                applyKeepAwake(checked)
            }
        }
        switchRow.addView(sw)
        card.addView(switchRow)
        applyKeepAwake(sw.isChecked)
        return card
    }

    private fun buildLogCard(): LinearLayout {
        val card = newCard()
        card.addView(cardTitle("日志"))
        logView = TextView(this).apply {
            text = "等待启动…"
            setTextColor(Color.parseColor("#9FB3C0"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            typeface = Typeface.MONOSPACE
            setLineSpacing(dp(4).toFloat(), 1f)
        }
        card.addView(logView)
        return card
    }

    // ---------------- 行为 ----------------

    private fun defaultDeviceId(): String {
        val raw = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID) ?: ""
        val tail = raw.takeLast(4).uppercase().ifEmpty { "0001" }
        return "P$tail"
    }

    private fun connect() {
        val host = hostInput.text.toString().trim()
        if (host.isEmpty()) {
            Toast.makeText(this, "请填写服务端 IP", Toast.LENGTH_SHORT).show()
            return
        }
        val port = portInput.text.toString().trim().toIntOrNull() ?: 8765
        val devId = idInput.text.toString().trim().ifEmpty { defaultDeviceId() }
        val devName = nameInput.text.toString().trim().ifEmpty { devId }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 10)
        }

        prefs.edit()
            .putString("host", host)
            .putString("port", port.toString())
            .putString("deviceId", devId)
            .putString("deviceName", devName)
            .apply()

        val intent = Intent(this, SlaveService::class.java).apply {
            action = SlaveService.ACTION_START
            putExtra(SlaveService.EXTRA_HOST, host)
            putExtra(SlaveService.EXTRA_PORT, port)
            putExtra(SlaveService.EXTRA_DEVICE_ID, devId)
            putExtra(SlaveService.EXTRA_DEVICE_NAME, devName)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(intent) else startService(intent)
        Bus.log("已请求连接 $host:$port")
    }

    // ---------------- 扫码 / 自动发现 ----------------

    private fun startScan() {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 20)
            return
        }
        try {
            startActivityForResult(Intent(this, QrScanActivity::class.java), 30)
        } catch (e: Exception) {
            Toast.makeText(this, "打不开相机：" + e.message, Toast.LENGTH_SHORT).show()
        }
    }

    private fun discover() {
        Toast.makeText(this, "正在局域网里找服务端…", Toast.LENGTH_SHORT).show()
        Bus.log("开始自动发现服务端")
        Thread {
            val found = Setup.discover(2000)
            runOnUiThread {
                if (found == null) {
                    Toast.makeText(
                        this,
                        "没找到。确认电脑上服务端已启动、手机和电脑在同一 Wi-Fi（有些路由器会拦截设备互访）",
                        Toast.LENGTH_LONG
                    ).show()
                    Bus.log("自动发现失败")
                } else {
                    fillAddress(found.first, found.second, "自动发现")
                }
            }
        }.start()
    }

    private fun fillAddress(host: String, port: Int, source: String) {
        hostInput.setText(host)
        portInput.setText(port.toString())
        prefs.edit().putString("host", host).putString("port", port.toString()).apply()
        Toast.makeText(this, "$source：$host:$port，点「连接并运行」", Toast.LENGTH_LONG).show()
        Bus.log("$source 填入 $host:$port")
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != 30 || resultCode != RESULT_OK) return
        val text = data?.getStringExtra(QrScanActivity.EXTRA_RESULT)
        val parsed = Setup.parseAddress(text)
        if (parsed == null) {
            Toast.makeText(this, "这个二维码里没有可用的地址：" + (text ?: ""), Toast.LENGTH_LONG).show()
            Bus.log("扫码失败：$text")
        } else {
            fillAddress(parsed.first, parsed.second, "扫码")
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 20 && grantResults.isNotEmpty() &&
            grantResults[0] == PackageManager.PERMISSION_GRANTED
        ) {
            startScan()
        }
    }

    private fun disconnect() {
        val intent = Intent(this, SlaveService::class.java).apply { action = SlaveService.ACTION_STOP }
        startService(intent)
        stopService(intent)
        Bus.log("已手动断开")
    }

    private fun applyKeepAwake(on: Boolean) {
        if (on) {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    private fun safeStart(intent: Intent): Boolean = try {
        startActivity(intent)
        true
    } catch (e: Exception) {
        Log.w("Main", "无法打开页面", e)
        false
    }

    // ---------------- 状态渲染 ----------------

    override fun onState(s: Bus.Snapshot) {
        connValue.text = when {
            s.connected -> "已连接 · ${s.address}"
            SlaveService.isRunning -> "重连中 · ${s.address}"
            else -> "未连接"
        }
        connValue.setTextColor(if (s.connected) accent else warn)

        clockValue.text = if (s.clockReady)
            "${s.clockQuality} · RTT ${s.rtt.toInt()}ms" else "校准中…"

        torchValue.text = when {
            !s.torchSupported -> "不可用"
            s.brightness -> "支持亮度 · ${s.maxLevel} 档"
            else -> "仅开关（已降级）"
        }
        torchValue.setTextColor(if (!s.torchSupported) warn else textMain)

        showValue.text = when {
            s.preview -> "预演模式（不亮灯）"
            s.effectName.isEmpty() -> "待命"
            else -> "${s.effectName} · ${if (s.bpm > 0) "%.0f".format(s.bpm) + " BPM" else ""}"
        }

        countValue.text = "${s.fired} / ${s.muted}"
        queueValue.text = "${s.pending} / ${s.dropped}"
        errValue.text = "${s.avgErrMs}ms / ${s.compMs}ms"

        connectBtn.isEnabled = true
        connectBtn.alpha = 1f
        disconnectBtn.isEnabled = SlaveService.isRunning
        disconnectBtn.alpha = if (SlaveService.isRunning) 1f else 0.45f

        if (s.logs.isNotEmpty()) {
            logView.text = s.logs.take(14).joinToString("\n")
        }
    }
}