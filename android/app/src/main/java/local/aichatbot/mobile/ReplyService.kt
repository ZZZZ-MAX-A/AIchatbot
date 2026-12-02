package local.aichatbot.mobile

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

internal class ReplyService : Service() {
    private class PendingTurn(val profile: Profile, val client: ChatApi, val outgoing: Outgoing) {
        val result = CompletableDeferred<Unit>()
        var started = false
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val id = intent?.getStringExtra(EXTRA_TURN)
        val turn = pending[id]
        if (turn == null || turn.started) {
            if (pending.isEmpty()) stopSelf(startId)
            return START_NOT_STICKY
        }
        try {
            createChannels()
            ServiceCompat.startForeground(this, WAITING_ID, waitingNotification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } catch (error: RuntimeException) {
            pending.remove(id)
            turn.result.completeExceptionally(error)
            if (pending.isEmpty()) stopSelf(startId)
            return START_NOT_STICKY
        }

        turn.started = true
        scope.launch {
            try {
                sendWaitingForReply(turn.client, turn.outgoing)
                turn.result.complete(Unit)
                notifyReply(turn.profile)
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                turn.result.completeExceptionally(error)
            } finally {
                if (!turn.result.isCompleted) turn.result.completeExceptionally(IOException("等待回复已中断"))
                pending.remove(id)
                if (pending.isEmpty()) {
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        scope.cancel()
        stopSelf()
    }

    override fun onDestroy() {
        scope.cancel()
        for (turn in pending.values) turn.result.completeExceptionally(IOException("等待回复已中断"))
        pending.clear()
        super.onDestroy()
    }

    private fun createChannels() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannels(listOf(
            NotificationChannel(WAITING_CHANNEL, "等待回复", NotificationManager.IMPORTANCE_LOW).apply {
                setShowBadge(false)
                lockscreenVisibility = Notification.VISIBILITY_SECRET
            },
            NotificationChannel(REPLY_CHANNEL, "角色回复", NotificationManager.IMPORTANCE_HIGH),
        ))
    }

    private fun waitingNotification(): Notification = NotificationCompat.Builder(this, WAITING_CHANNEL)
        .setSmallIcon(android.R.drawable.stat_notify_chat)
        .setContentTitle("正在等待回复")
        .setContentIntent(chatIntent(null))
        .setVisibility(NotificationCompat.VISIBILITY_SECRET)
        .setOngoing(true)
        .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
        .build()

    private fun notifyReply(profile: Profile) {
        val unlocked = getSystemService(PowerManager::class.java).isInteractive &&
            !getSystemService(KeyguardManager::class.java).isKeyguardLocked
        if (unlocked && visibleRole == profile.id) return
        try {
            val manager = NotificationManagerCompat.from(this)
            if (!manager.areNotificationsEnabled()) return
            val notification = NotificationCompat.Builder(this, REPLY_CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_chat)
                .setContentTitle("${profile.name}回复了")
                .setContentText("点按查看回复")
                .setContentIntent(chatIntent(profile.id))
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .setCategory(NotificationCompat.CATEGORY_MESSAGE)
                .setAutoCancel(true)
                .build()
            manager.notify(profile.id, REPLY_ID, notification)
        } catch (_: SecurityException) {
            // The user may revoke notification permission while a reply is pending.
        }
    }

    private fun chatIntent(role: String?): PendingIntent {
        val intent = Intent(this, MainActivity::class.java)
            .setAction("$packageName.REPLY.${role.orEmpty()}")
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_ROLE, role)
        return PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_IMMUTABLE)
    }

    companion object {
        internal const val EXTRA_ROLE = "reply_role"
        private const val EXTRA_TURN = "turn"
        private const val WAITING_CHANNEL = "reply_waiting"
        private const val REPLY_CHANNEL = "chat_reply"
        private const val WAITING_ID = 1
        private const val REPLY_ID = 2
        private val pending = mutableMapOf<String, PendingTurn>()
        internal var visibleRole: String? = null

        internal suspend fun send(context: Context, profile: Profile, client: ChatApi, outgoing: Outgoing) {
            val turn = PendingTurn(profile, client, outgoing)
            pending[outgoing.id] = turn
            val intent = Intent(context, ReplyService::class.java).putExtra(EXTRA_TURN, outgoing.id)
            try {
                ContextCompat.startForegroundService(context, intent)
            } catch (_: IllegalStateException) {
                pending.remove(outgoing.id)
                sendWaitingForReply(client, outgoing)
                return
            }
            turn.result.await()
        }

        private suspend fun sendWaitingForReply(client: ChatApi, outgoing: Outgoing) {
            try {
                client.send(outgoing)
            } catch (error: IOException) {
                if (error is RequestError) throw error
                // Reuse the request ID so the server can return the same committed reply.
                delay(1_500)
                client.send(outgoing)
            }
        }
    }
}
