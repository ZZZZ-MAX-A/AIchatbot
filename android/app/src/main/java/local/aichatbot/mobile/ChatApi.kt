package local.aichatbot.mobile

import android.util.Base64
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URLEncoder
import java.time.LocalDate
import java.time.ZoneId
import org.json.JSONObject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

data class Profile(val id: String, val name: String, val hasPortrait: Boolean)
data class ChatMessage(
    val id: Long, val role: String, val text: String, val time: String,
    val kind: String, val media: String, val requestId: String = "",
    val stickerId: Long? = null,
)
data class HistoryPage(val messages: List<ChatMessage>, val hasMore: Boolean)
data class Attachment(val file: File, val name: String, val mime: String, val kind: String)
data class Outgoing(val id: String, val text: String, val attachment: Attachment?)
data class CommandResult(val reply: String, val compressed: Boolean)
class RequestError(val status: Int, message: String) : IOException(message)

internal fun serverAddress(value: String): String {
    val input = value.trim().trimEnd('/')
    val address = URI(if ("://" in input) input else "http://$input")
    require(address.scheme in listOf("http", "https") && address.host != null &&
        address.userInfo == null && address.query == null && address.fragment == null &&
        address.path.isNullOrEmpty() && address.port in -1..65535 && address.port != 0
    ) { "请输入电脑地址，例如 192.168.1.20:8091" }
    if (address.scheme == "http") {
        val parts = address.host.split('.').map { it.toIntOrNull() ?: -1 }
        require(parts.size == 4 && parts.all { it in 0..255 } &&
            (parts[0] == 10 || parts[0] == 192 && parts[1] == 168 ||
                parts[0] == 172 && parts[1] in 16..31 || address.host == "127.0.0.1")
        ) { "请输入电脑的局域网 IPv4 地址" }
    }
    return address.toString()
}

class ChatApi(private val base: String, private val token: String = "", private val roleId: String? = null) {
    private suspend fun <T> request(
        path: String,
        body: ByteArray? = null,
        attachment: Attachment? = null,
        text: String = "",
        turn: Boolean = false,
        method: String = if (body == null && attachment == null) "GET" else "POST",
        read: (HttpURLConnection) -> T,
    ): T = withContext(Dispatchers.IO) {
        val prefix = if (roleId == null) "/mobile/v1" else "/mobile/v1/roles/$roleId"
        val connection = URI("$base$prefix/$path").toURL().openConnection() as HttpURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.requestMethod = method
            connection.connectTimeout = 5000
            connection.readTimeout = if (turn) 300_000 else 15_000
            if (token.isNotEmpty()) connection.setRequestProperty("Authorization", "Bearer $token")
            if (body != null || attachment != null) {
                connection.doOutput = true
                if (attachment != null) {
                    connection.setRequestProperty("Content-Type", attachment.mime)
                    connection.setRequestProperty("X-Caption", Base64.encodeToString(text.toByteArray(), Base64.NO_WRAP))
                    connection.setFixedLengthStreamingMode(attachment.file.length())
                    attachment.file.inputStream().use { source ->
                        connection.outputStream.use { target -> source.copyTo(target) }
                    }
                } else if (body != null) {
                    connection.setRequestProperty("Content-Type", "application/json")
                    connection.setFixedLengthStreamingMode(body.size)
                    connection.outputStream.use { it.write(body) }
                }
            }
            val status = connection.responseCode
            if (status !in 200..299) {
                val explanation = runCatching {
                    connection.errorStream?.bufferedReader()?.use { JSONObject(it.readText()).optString("detail") }
                }.getOrNull()
                throw RequestError(status, explanation?.takeIf { it.isNotBlank() && !it.startsWith("[") }
                    ?: "请求失败 ($status)")
            }
            read(connection)
        } finally {
            connection.disconnect()
        }
    }

    private fun json(connection: HttpURLConnection): JSONObject =
        connection.inputStream.bufferedReader().use { JSONObject(it.readText()) }

    suspend fun pair(code: String): String {
        val body = JSONObject().put("code", code).toString().toByteArray()
        return request("pair", body) { json(it).getString("token") }
    }

    private fun parseProfile(data: JSONObject): Profile {
        val id = data.getString("id")
        check(id.matches(Regex("[0-9a-f]{24}")))
        return Profile(id, data.getString("name"), data.getBoolean("portrait"))
    }

    suspend fun profile() = request("profile") { parseProfile(json(it)) }

    suspend fun roles() = request("roles") {
        val roles = json(it).getJSONArray("roles")
        List(roles.length()) { index -> parseProfile(roles.getJSONObject(index)) }
    }

    suspend fun messages(before: Long? = null) = request(
        if (before == null) "messages" else "messages?before=$before",
    ) { parseHistory(json(it)) }

    suspend fun searchHistory(keyword: String, date: LocalDate?, before: Long? = null): HistoryPage {
        val query = buildList {
            if (keyword.isNotBlank()) add("q=" + URLEncoder.encode(keyword, "UTF-8"))
            if (date != null) {
                val zone = ZoneId.systemDefault()
                add("start=" + date.atStartOfDay(zone).toInstant())
                add("end=" + date.plusDays(1).atStartOfDay(zone).toInstant())
            }
            if (before != null) add("before=$before")
        }.joinToString("&")
        return request("messages/search?$query") { parseHistory(json(it)) }
    }

    suspend fun historyAround(id: Long) = request("messages/around/$id") { parseHistory(json(it)) }

    private fun parseHistory(data: JSONObject): HistoryPage {
        val items = data.getJSONArray("messages")
        val messages = List(items.length()) { index ->
            val item = items.getJSONObject(index)
            ChatMessage(item.getLong("id"), item.getString("role"), item.getString("text"),
                item.getString("time"), item.getString("kind"), item.getString("media"), item.optString("request_id"),
                item.optLong("sticker").takeIf { it > 0 })
        }
        return HistoryPage(messages, data.getBoolean("has_more"))
    }

    suspend fun deleteMessage(id: Long) = request("messages/$id", method = "DELETE") { Unit }

    suspend fun send(turn: Outgoing) {
        val media = turn.attachment
        if (media == null) {
            val body = JSONObject().put("id", turn.id).put("text", turn.text).toString().toByteArray()
            request("messages", body, turn = true) { json(it).getLong("reply_id") }
        } else {
            request("media/${turn.id}/${media.kind}", attachment = media, text = turn.text, turn = true) {
                json(it).getLong("reply_id")
            }
        }
    }

    suspend fun command(turn: Outgoing): CommandResult {
        val body = JSONObject().put("id", turn.id).put("text", turn.text).toString().toByteArray()
        return request("commands", body, turn = true) {
            val data = json(it)
            CommandResult(data.getString("reply"), data.optBoolean("compressed"))
        }
    }

    suspend fun portrait() = request("portrait") { it.inputStream.use { input -> input.readBytes() } }

    suspend fun download(id: String, directory: File) = download("media/$id", id, directory)

    suspend fun downloadSticker(id: Long, directory: File): File =
        download("stickers/$id", id.toString(), directory).first

    private suspend fun download(path: String, id: String, directory: File): Pair<File, String> = request(path) { connection ->
        val mime = connection.contentType.substringBefore(';')
        val extension = when (mime) {
            "image/jpeg" -> "jpg"
            "image/png" -> "png"
            "image/webp" -> "webp"
            "image/gif" -> "gif"
            "video/quicktime" -> "mov"
            "video/webm" -> "webm"
            "audio/mp4" -> "m4a"
            else -> "mp4"
        }
        val target = File(directory, "$id.$extension")
        if (!target.exists()) {
            val temporary = File.createTempFile("media-", ".part", directory)
            try {
                connection.inputStream.use { input -> temporary.outputStream().use { input.copyTo(it) } }
                if (!temporary.renameTo(target) && !target.isFile) throw IOException("附件保存失败")
            } finally {
                temporary.delete()
            }
        }
        target to mime
    }
}
