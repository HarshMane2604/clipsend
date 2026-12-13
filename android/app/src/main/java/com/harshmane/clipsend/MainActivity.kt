package com.harshmane.clipsend

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/** One screen: scan the laptop's QR once, then the background service does the rest. */
class MainActivity : Activity() {

    companion object {
        const val ACTION_STATUS = "com.harshmane.clipsend.STATUS"
    }

    private lateinit var status: TextView
    private lateinit var laptop: TextView
    private lateinit var batteryButton: Button

    private val statusReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = refresh()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        buildUi()

        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }

        // Already paired before? Reconnect straight away.
        if (prefs().getString(ClipService.KEY_URL, null) != null) startService()
    }

    @SuppressLint("UnspecifiedRegisterReceiverFlag")
    override fun onResume() {
        super.onResume()
        val filter = IntentFilter(ACTION_STATUS)
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(statusReceiver, filter, RECEIVER_NOT_EXPORTED)
        else registerReceiver(statusReceiver, filter)
        refresh()
    }

    override fun onPause() {
        unregisterReceiver(statusReceiver)
        super.onPause()
    }

    // --------------------------------------------------------------------- UI --

    private fun buildUi() {
        val pad = (24 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(pad, pad * 2, pad, pad)
        }
        root.addView(TextView(this).apply {
            text = "ClipSend"
            textSize = 28f
        })
        root.addView(TextView(this).apply {
            text = "Select text on your laptop, press the shortcut, and paste it here."
            textSize = 15f
            setPadding(0, pad / 2, 0, pad)
        })
        status = TextView(this).apply { textSize = 18f }
        laptop = TextView(this).apply { textSize = 13f; setPadding(0, pad / 4, 0, pad) }
        root.addView(status)
        root.addView(laptop)

        root.addView(button("Scan laptop QR") { scan() })
        root.addView(button("Stop") {
            startService(Intent(this, ClipService::class.java).setAction(ClipService.ACTION_STOP))
        })
        batteryButton = button("Let it run in the background") { askBatteryExemption() }
        root.addView(batteryButton)

        setContentView(root)
    }

    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = 12 }
    }

    private fun refresh() {
        val p = prefs()
        val url = p.getString(ClipService.KEY_URL, null)
        status.text = if (url == null) "Not paired yet" else p.getString(ClipService.KEY_STATUS, "Starting…")
        // Show only the address, never the secret token.
        laptop.text = url?.let { "Laptop: " + Uri.parse(it).host } ?: ""
        val pm = getSystemService(PowerManager::class.java)
        batteryButton.visibility =
            if (pm.isIgnoringBatteryOptimizations(packageName)) Button.GONE else Button.VISIBLE
    }

    // --------------------------------------------------------------- actions --

    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
            .build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { code ->
                val value = code.rawValue.orEmpty()
                if (value.startsWith("ws://") && "?t=" in value) {
                    prefs().edit().putString(ClipService.KEY_URL, value).apply()
                    // Restart the service so it uses the new address.
                    stopService(Intent(this, ClipService::class.java))
                    startService()
                    refresh()
                } else {
                    Toast.makeText(this, "That's not a ClipSend QR code", Toast.LENGTH_LONG).show()
                }
            }
            .addOnFailureListener {
                Toast.makeText(this, "Scanner failed: ${it.message}", Toast.LENGTH_LONG).show()
            }
    }

    private fun startService() {
        startForegroundService(Intent(this, ClipService::class.java))
    }

    @SuppressLint("BatteryLife")
    private fun askBatteryExemption() {
        startActivity(
            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
        )
    }

    private fun prefs() = getSharedPreferences(ClipService.PREFS, Context.MODE_PRIVATE)
}
