package com.harshmane.clipsend

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.widget.Toast
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Keeps one WebSocket open to the laptop and copies every message to the clipboard.
 * Runs as a foreground service (permanent notification) so Android doesn't kill it.
 */
class ClipService : Service() {

    companion object {
        const val ACTION_STOP = "com.harshmane.clipsend.STOP"
        const val PREFS = "clipsend"
        const val KEY_URL = "url"
        const val KEY_STATUS = "status"

        private const val CH_STATUS = "status"
        private const val CH_LINKS = "links"
        private const val ID_STATUS = 1
        private const val ID_LINK = 2
        private const val BAD_TOKEN = 4001
    }

    private val main = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)      // keeps Wi-Fi from silently dropping the link
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private var socket: WebSocket? = null
    private var connected = false
    private var stopping = false
    private var retryDelayMs = 2_000L
    private val reconnect = Runnable { connect() }

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            // Wi-Fi came back: try right away instead of waiting for the next retry.
            main.post { if (!connected && !stopping) { retryDelayMs = 2_000L; connect() } }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannels()
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(networkCallback)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            shutdown("Stopped")
            return START_NOT_STICKY
        }
        val notification = statusNotification("Connecting to laptop…")
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(ID_STATUS, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(ID_STATUS, notification)
        }
        stopping = false
        if (!connected) connect()
        return START_STICKY
    }

    override fun onDestroy() {
        stopping = true
        main.removeCallbacks(reconnect)
        socket?.close(1000, "bye")
        runCatching {
            getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(networkCallback)
        }
        super.onDestroy()
    }

    // ------------------------------------------------------------ connection --

    private fun connect() {
        main.removeCallbacks(reconnect)
        val url = prefs().getString(KEY_URL, null)
        if (url == null) { shutdown("Scan the QR code first"); return }
        socket?.cancel()
        setStatus("Connecting to laptop…")
        socket = client.newWebSocket(Request.Builder().url(url).build(), Listener())
    }

    private fun scheduleReconnect() {
        if (stopping) return
        main.removeCallbacks(reconnect)
        main.postDelayed(reconnect, retryDelayMs)
        retryDelayMs = (retryDelayMs * 2).coerceAtMost(30_000L)
    }

    private inner class Listener : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            main.post {
                connected = true
                retryDelayMs = 2_000L
                setStatus("Connected to laptop")
            }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            main.post { handleMessage(text) }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
            main.post {
                connected = false
                if (code == BAD_TOKEN) shutdown("Laptop changed its key. Scan the QR again.")
                else { setStatus("Laptop disconnected, retrying…"); scheduleReconnect() }
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            main.post {
                if (webSocket != socket) return@post   // an old socket we already replaced
                connected = false
                setStatus("Can't reach laptop, retrying…")
                scheduleReconnect()
            }
        }
    }

    // --------------------------------------------------------------- messages --

    private fun handleMessage(raw: String) {
        val msg = runCatching { JSONObject(raw) }.getOrNull() ?: return
        val text = msg.optString("text")
        if (text.isEmpty()) return
        val isLink = msg.optString("type") == "link"

        val clipboard = getSystemService(ClipboardManager::class.java)
        clipboard.setPrimaryClip(ClipData.newPlainText("ClipSend", text))
        Toast.makeText(this, if (isLink) "Link copied from laptop" else "Text copied from laptop",
            Toast.LENGTH_SHORT).show()

        if (isLink) showLinkNotification(text)
    }

    private fun showLinkNotification(url: String) {
        val open = PendingIntent.getActivity(
            this, 0, Intent(Intent.ACTION_VIEW, Uri.parse(url)),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val n = Notification.Builder(this, CH_LINKS)
            .setSmallIcon(android.R.drawable.ic_menu_share)
            .setContentTitle("Link from laptop (copied)")
            .setContentText(url)
            .setContentIntent(open)
            .setAutoCancel(true)
            .addAction(Notification.Action.Builder(null, "Open", open).build())
            .build()
        notifications().notify(ID_LINK, n)
    }

    // ------------------------------------------------------------------ helpers --

    private fun shutdown(status: String) {
        stopping = true
        connected = false
        main.removeCallbacks(reconnect)
        socket?.close(1000, "bye")
        socket = null
        saveStatus(status)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun setStatus(text: String) {
        saveStatus(text)
        notifications().notify(ID_STATUS, statusNotification(text))
    }

    private fun saveStatus(text: String) {
        prefs().edit().putString(KEY_STATUS, text).apply()
        sendBroadcast(Intent(MainActivity.ACTION_STATUS).setPackage(packageName))
    }

    private fun statusNotification(text: String): Notification {
        val openApp = PendingIntent.getActivity(
            this, 1, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE
        )
        val stop = PendingIntent.getService(
            this, 2, Intent(this, ClipService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CH_STATUS)
            .setSmallIcon(android.R.drawable.ic_menu_share)
            .setContentTitle("ClipSend")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(openApp)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
    }

    private fun createChannels() {
        notifications().createNotificationChannel(
            NotificationChannel(CH_STATUS, "Connection status", NotificationManager.IMPORTANCE_LOW)
        )
        notifications().createNotificationChannel(
            NotificationChannel(CH_LINKS, "Links from laptop", NotificationManager.IMPORTANCE_DEFAULT)
        )
    }

    private fun notifications() = getSystemService(NotificationManager::class.java)
    private fun prefs() = getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
