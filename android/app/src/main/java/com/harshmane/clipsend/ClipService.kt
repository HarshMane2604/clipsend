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
import android.net.wifi.WifiManager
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
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlin.concurrent.thread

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
        private const val BEACON_PORT = 8767
    }

    private val main = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)      // keeps Wi-Fi from silently dropping the link
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private var socket: WebSocket? = null
    private var connected = false
    private var connecting = false
    private var beaconSocket: DatagramSocket? = null
    private var multicastLock: WifiManager.MulticastLock? = null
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
        startBeaconListener()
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
        stopBeaconListener()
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
        connecting = true
        setStatus("Connecting to laptop…")
        // The token stays on the phone: connect to the bare address, then answer the challenge.
        val bare = Uri.parse(url).buildUpon().clearQuery().build().toString()
        socket = client.newWebSocket(Request.Builder().url(bare).build(), Listener())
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
                connecting = false
                retryDelayMs = 2_000L
                setStatus("Connected, checking key…")
            }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            val msg = runCatching { JSONObject(text) }.getOrNull() ?: return
            when (msg.optString("type")) {
                "hello" -> {
                    // Prove we hold the token without sending it.
                    val keys = keys() ?: return
                    val answer = hex(hmac(keys.second, msg.optString("challenge").toByteArray()))
                    webSocket.send(JSONObject().put("type", "auth").put("auth", answer).toString())
                    main.post { setStatus("Connected to laptop 🔒") }
                }
                "sealed" -> {
                    val plain = decrypt(msg) ?: return   // tampered or wrong key: ignore
                    main.post { handleMessage(plain) }
                }
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
            main.post {
                connected = false
                connecting = false
                if (code == BAD_TOKEN) shutdown("Laptop didn't accept this key. Update both sides, or scan the QR again.")
                else { setStatus("Laptop disconnected, retrying…"); scheduleReconnect() }
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            main.post {
                if (webSocket != socket) return@post   // an old socket we already replaced
                connected = false
                connecting = false
                setStatus("Can't reach laptop, retrying…")
                scheduleReconnect()
            }
        }
    }

    // ------------------------------------------------------- address beacon --

    /**
     * The laptop broadcasts its current address every 2 s, signed with the token.
     * If the address changed (Wi-Fi or hotspot reconnected), switch to it and reconnect.
     */
    private fun startBeaconListener() {
        multicastLock = getSystemService(WifiManager::class.java)
            .createMulticastLock("clipsend-beacon")
            .apply { setReferenceCounted(false); acquire() }   // lets broadcasts through when the screen is off
        thread(isDaemon = true, name = "clipsend-beacon") {
            val sock = runCatching {
                DatagramSocket(null).apply {
                    reuseAddress = true
                    broadcast = true
                    bind(InetSocketAddress(BEACON_PORT))
                }
            }.getOrNull() ?: return@thread
            beaconSocket = sock
            val buf = ByteArray(1024)
            while (!sock.isClosed) {
                val packet = DatagramPacket(buf, buf.size)
                try { sock.receive(packet) } catch (e: Exception) { break }
                val found = verifyBeacon(String(packet.data, 0, packet.length)) ?: continue
                main.post { onBeacon(found.first, found.second) }
            }
        }
    }

    private fun stopBeaconListener() {
        beaconSocket?.close()
        beaconSocket = null
        runCatching { multicastLock?.release() }
        multicastLock = null
    }

    /** Returns (ip, port) only if the beacon was signed with our token. */
    private fun verifyBeacon(raw: String): Pair<String, Int>? {
        val token = savedUri()?.getQueryParameter("t") ?: return null
        return try {
            val outer = JSONObject(raw)
            val payload = outer.getString("p")
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(token.toByteArray(), "HmacSHA256"))
            val expected = mac.doFinal(payload.toByteArray()).joinToString("") { "%02x".format(it) }
            val signed = MessageDigest.isEqual(expected.toByteArray(), outer.getString("s").toByteArray())
            val p = JSONObject(payload)
            if (signed && p.optString("app") == "clipsend") p.getString("ip") to p.getInt("port") else null
        } catch (e: Exception) {
            null
        }
    }

    private fun onBeacon(ip: String, port: Int) {
        if (stopping) return
        val uri = savedUri() ?: return
        if (uri.host != ip || uri.port != port) {
            val token = uri.getQueryParameter("t") ?: return
            prefs().edit().putString(KEY_URL, "ws://$ip:$port/?t=$token").apply()
            setStatus("Laptop moved to $ip, reconnecting…")
            retryDelayMs = 2_000L
            connect()
        } else if (!connected && !connecting) {
            // Same address, and the laptop is clearly back: don't wait for the retry timer.
            retryDelayMs = 2_000L
            connect()
        }
    }

    private fun savedUri(): Uri? = prefs().getString(KEY_URL, null)?.let { Uri.parse(it) }

    // ---------------------------------------------------------------- crypto --

    /** (encryption key, auth key), both derived from the token in the QR. */
    private fun keys(): Pair<ByteArray, ByteArray>? {
        val token = savedUri()?.getQueryParameter("t")?.toByteArray() ?: return null
        return hmac(token, "clipsend-v2 encryption".toByteArray()) to
            hmac(token, "clipsend-v2 auth".toByteArray())
    }

    /** AES-256-GCM. Returns null if the message was altered or used another key. */
    private fun decrypt(msg: JSONObject): String? = try {
        val nonce = Base64.getDecoder().decode(msg.getString("n"))
        val data = Base64.getDecoder().decode(msg.getString("c"))
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(keys()!!.first, "AES"), GCMParameterSpec(128, nonce))
        String(cipher.doFinal(data), Charsets.UTF_8)
    } catch (e: Exception) {
        null
    }

    private fun hmac(key: ByteArray, data: ByteArray): ByteArray =
        Mac.getInstance("HmacSHA256").run { init(SecretKeySpec(key, "HmacSHA256")); doFinal(data) }

    private fun hex(bytes: ByteArray) = bytes.joinToString("") { "%02x".format(it) }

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
        connecting = false
        main.removeCallbacks(reconnect)
        socket?.close(1000, "bye")
        socket = null
        stopBeaconListener()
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
