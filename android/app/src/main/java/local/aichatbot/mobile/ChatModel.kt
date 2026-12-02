package local.aichatbot.mobile

import android.app.Application
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.OpenableColumns
import android.util.AtomicFile
import androidx.compose.ui.unit.IntSize
import androidx.core.content.edit
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import java.io.File
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

internal val chatFontSizes = 14..24 step 2
internal val bubbleTransparencyRange = 0..80
private const val defaultChatFontSize = 16
private const val defaultBubbleTransparency = 38

data class ChatState(
    val address: String = "", val profile: Profile? = null, val avatar: Bitmap? = null,
    val portrait: Bitmap? = null, val messages: List<ChatMessage> = emptyList(),
    val hasMore: Boolean = false, val busy: Boolean = false, val sending: Boolean = false,
    val failed: Outgoing? = null, val error: String? = null, val attachment: Attachment? = null,
    val connected: Boolean = false,
    val avatarDraft: Bitmap? = null,
    val avatarBusy: Boolean = false,
    val avatarError: String? = null,
    val chatFontSize: Int = defaultChatFontSize,
    val bubbleTransparency: Int = defaultBubbleTransparency,
    val bubbleStyle: BubbleStyle = BubbleStyle.Default,
    val showPortrait: Boolean = true,
    val customBackground: Bitmap? = null,
    val croppedPortrait: Bitmap? = null,
    val backgroundDraft: Bitmap? = null,
    val editingPortrait: Boolean = false,
    val backgroundBusy: Boolean = false,
    val backgroundError: String? = null,
    val pendingTurn: Outgoing? = null,
    val commandExchanges: List<CommandExchange> = emptyList(),
)

data class CommandExchange(
    val turn: Outgoing, val result: String, val afterMessageId: Long,
    val showCommand: Boolean = true, val showResult: Boolean = true,
)

internal fun Outgoing.isCommand() = attachment == null && text.startsWith("/")

class ChatModel(private val app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("lan-chat", 0)
    private var token = prefs.getString("token", "").orEmpty()
    private val storedAddress = prefs.getString("address", "").orEmpty()
    private val _state = MutableStateFlow(ChatState(
        address = storedAddress,
        chatFontSize = prefs.getInt("chat_font_size", defaultChatFontSize)
            .takeIf { it in chatFontSizes } ?: defaultChatFontSize,
        bubbleTransparency = prefs.getInt("bubble_transparency", defaultBubbleTransparency)
            .coerceIn(bubbleTransparencyRange),
        bubbleStyle = savedBubbleStyle(null),
    ))
    val state = _state.asStateFlow()
    private val _roles = MutableStateFlow<List<Profile>>(emptyList())
    val roles = _roles.asStateFlow()
    private val _sendingRoles = MutableStateFlow<Set<String>>(emptySet())
    val sendingRoles = _sendingRoles.asStateFlow()
    private val roleStates = mutableMapOf<String, ChatState>()
    private var primaryId: String? = null
    private var requiresPairing = false
    private var foreground = false
    private var reconnect: Job? = null
    private var notificationRole: String? = null
    private val mediaDirectory = File(app.cacheDir, "chat-media").apply { mkdirs() }

    init {
        viewModelScope.launch {
            state.collect { current ->
                if (foreground) ReplyService.visibleRole = current.profile?.id
                if (!current.busy && !current.backgroundBusy && notificationRole != null && _roles.value.isNotEmpty()) {
                    val requested = _roles.value.firstOrNull { it.id == notificationRole }
                    notificationRole = null
                    if (requested != null) switchRole(requested)
                }
            }
        }
    }

    fun openReply(roleId: String) {
        val current = state.value
        val profile = _roles.value.firstOrNull { it.id == roleId }
        if (profile != null && !current.busy && !current.backgroundBusy) switchRole(profile)
        else notificationRole = roleId
    }

    fun enterForeground() {
        foreground = true
        ReplyService.visibleRole = state.value.profile?.id
        reconnect?.cancel()
        reconnect = viewModelScope.launch {
            var syncOnResume = true
            var retryDelay = 1_000L
            while (true) {
                val current = state.value
                if (token.isNotEmpty() && !requiresPairing && !current.busy && !current.sending &&
                    (syncOnResume || !current.connected)) {
                    val request = if (current.profile == null) connect(current.address, "") else refresh()
                    request?.join()
                    syncOnResume = false
                    if (!state.value.connected && !requiresPairing) {
                        delay(retryDelay)
                        retryDelay = (retryDelay * 2).coerceAtMost(30_000)
                        continue
                    }
                }
                retryDelay = 1_000L
                // Wait for the current send or an operation that marks the connection unavailable.
                if (requiresPairing || token.isEmpty()) {
                    state.first { token.isNotEmpty() && !requiresPairing }
                    continue
                }
                if (syncOnResume || !state.value.connected) delay(500)
                else state.first { !it.connected }
            }
        }
    }

    fun leaveForeground() {
        foreground = false
        ReplyService.visibleRole = null
        reconnect?.cancel()
    }

    private fun api(chat: ChatState = state.value) =
        ChatApi(chat.address, token, chat.profile?.id?.takeUnless { it == primaryId })

    internal fun historyClient(): ChatApi = api()

    private fun roleState(id: String): ChatState? =
        state.value.takeIf { it.profile?.id == id } ?: roleStates[id]

    private fun updateRole(id: String, change: (ChatState) -> ChatState) {
        if (state.value.profile?.id == id) _state.update(change)
        else roleStates[id]?.let { roleStates[id] = change(it) }
    }

    private fun avatarFile(profile: Profile) = File(app.filesDir, "avatar-${profile.id}.jpg")
    private fun backgroundFile(profile: Profile, portrait: Boolean = false): AtomicFile {
        val kind = if (portrait) "portrait-crop" else "background"
        return AtomicFile(File(app.filesDir, "$kind-${profile.id}.jpg"))
    }

    private fun readSavedBackground(profile: Profile, portrait: Boolean = false): Bitmap? = try {
        backgroundFile(profile, portrait).openRead().use { BitmapFactory.decodeStream(it) }
    } catch (_: IOException) {
        null
    }

    internal fun portraitCrop(profile: Profile): BackgroundCrop = BackgroundCrop(
        prefs.getFloat("portrait_x_${profile.id}", .5f),
        prefs.getFloat("portrait_y_${profile.id}", .5f),
        prefs.getFloat("portrait_zoom_${profile.id}", 1f),
    )

    fun setChatFontSize(size: Int) {
        require(size in chatFontSizes)
        if (state.value.chatFontSize == size) return
        prefs.edit { putInt("chat_font_size", size) }
        _state.update { it.copy(chatFontSize = size) }
    }

    fun setBubbleTransparency(percent: Int) {
        val value = percent.coerceIn(bubbleTransparencyRange)
        if (value == state.value.bubbleTransparency) return
        prefs.edit { putInt("bubble_transparency", value) }
        _state.update { it.copy(bubbleTransparency = value) }
    }

    private fun savedBubbleStyle(roleId: String?): BubbleStyle {
        val name = roleId?.let { prefs.getString("bubble_style_$it", null) }
            ?: prefs.getString("bubble_style", null)
        return BubbleStyle.entries.firstOrNull { it.name == name } ?: BubbleStyle.Default
    }

    fun setBubbleStyle(style: BubbleStyle) {
        val role = state.value.profile ?: return
        if (state.value.bubbleStyle == style) return
        prefs.edit { putString("bubble_style_${role.id}", style.name) }
        _state.update { it.copy(bubbleStyle = style) }
    }

    fun setBackgroundVisible(visible: Boolean) {
        val profile = state.value.profile ?: return
        prefs.edit { putBoolean("show_background_${profile.id}", visible) }
        _state.update { it.copy(showPortrait = visible) }
    }

    fun pickBackground(uri: Uri) {
        val profile = state.value.profile ?: return
        if (state.value.backgroundBusy) return
        _state.update { it.copy(backgroundDraft = null, editingPortrait = false, backgroundBusy = true, backgroundError = null) }
        viewModelScope.launch {
            try {
                val image = withContext(Dispatchers.IO) { readBackgroundImage(app.contentResolver, uri) }
                if (state.value.profile == profile) _state.update { it.copy(backgroundDraft = image) }
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                if (state.value.profile == profile) _state.update { it.copy(backgroundError = "无法打开这张图片") }
            } finally {
                if (state.value.profile == profile) _state.update { it.copy(backgroundBusy = false) }
            }
        }
    }

    fun adjustPortrait() {
        val original = state.value.portrait ?: return
        if (state.value.backgroundBusy) return
        _state.update { it.copy(backgroundDraft = original, editingPortrait = true, backgroundError = null) }
    }

    fun cancelBackgroundCrop() {
        if (!state.value.backgroundBusy) _state.update {
            it.copy(backgroundDraft = null, editingPortrait = false, backgroundError = null)
        }
    }

    internal fun saveBackground(frame: IntSize, crop: BackgroundCrop) {
        val profile = state.value.profile ?: return
        val original = state.value.backgroundDraft ?: return
        if (state.value.backgroundBusy) return
        val editingPortrait = state.value.editingPortrait
        _state.update { it.copy(backgroundBusy = true, backgroundError = null) }
        viewModelScope.launch {
            try {
                val image = withContext(Dispatchers.IO) {
                    val cropped = cropBackground(original, frame, crop)
                    val file = backgroundFile(profile, editingPortrait)
                    val stream = file.startWrite()
                    try {
                        if (!cropped.compress(Bitmap.CompressFormat.JPEG, 92, stream)) {
                            throw IOException("无法保存背景")
                        }
                        file.finishWrite(stream)
                    } catch (error: Exception) {
                        file.failWrite(stream)
                        throw error
                    }
                    cropped
                }
                prefs.edit {
                    putBoolean("show_background_${profile.id}", true)
                    putBoolean("use_portrait_${profile.id}", editingPortrait)
                    if (editingPortrait) {
                        putFloat("portrait_x_${profile.id}", crop.x)
                        putFloat("portrait_y_${profile.id}", crop.y)
                        putFloat("portrait_zoom_${profile.id}", crop.zoom)
                    }
                }
                if (state.value.profile == profile) _state.update {
                    it.copy(
                        customBackground = if (editingPortrait) null else image,
                        croppedPortrait = if (editingPortrait) image else it.croppedPortrait,
                        backgroundDraft = null, editingPortrait = false, showPortrait = true,
                    )
                }
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                if (state.value.profile == profile) _state.update { it.copy(backgroundError = "背景保存失败，请重试") }
            } finally {
                if (state.value.profile == profile) _state.update { it.copy(backgroundBusy = false) }
            }
        }
    }

    fun resetBackground() {
        val profile = state.value.profile ?: return
        if (state.value.backgroundBusy) return
        prefs.edit {
            putBoolean("use_portrait_${profile.id}", true)
            remove("portrait_x_${profile.id}")
            remove("portrait_y_${profile.id}")
            remove("portrait_zoom_${profile.id}")
        }
        backgroundFile(profile, portrait = true).delete()
        setBackgroundVisible(true)
        _state.update { it.copy(customBackground = null, croppedPortrait = null, backgroundError = null) }
    }

    private fun handleError(error: Throwable, affectConnection: Boolean = true, roleId: String? = null) {
        if (error is CancellationException) throw error
        val message = when (error) {
            is RequestError -> error.message
            is IOException -> error.message?.takeIf { !it.any { char -> char.code in 32..126 && char.isLetter() } && it.isNotBlank() }
                ?: "请求未完成。请检查电脑服务和网络"
            else -> error.message?.takeIf { it.startsWith("请输入") } ?: "操作失败，请重试"
        }
        val change: (ChatState) -> ChatState = {
            it.copy(error = message ?: "操作失败，请重试", connected =
                if (affectConnection && (error is IOException && error !is RequestError || error is RequestError && error.status == 401)) false
                else it.connected)
        }
        if (affectConnection && error is RequestError && error.status == 401) requiresPairing = true
        if (roleId == null) _state.update(change) else updateRole(roleId, change)
    }

    fun dismissError() = _state.update { it.copy(error = null) }

    fun connect(address: String, code: String): Job? {
        if (state.value.busy || _sendingRoles.value.isNotEmpty()) return null
        _state.update { it.copy(busy = true, error = null) }
        return viewModelScope.launch {
            try {
                val base = serverAddress(address)
                val newToken = if (code.isBlank() && base == state.value.address && token.isNotBlank()) token
                    else ChatApi(base).pair(code.trim())
                val client = ChatApi(base, newToken)
                val primary = client.profile()
                val profiles = try { client.roles() } catch (error: RequestError) {
                    if (error.status != 404) throw error
                    listOf(primary)
                }
                val preferred = prefs.getString("active_role", null)
                val profile = profiles.firstOrNull { it.id == preferred } ?: primary
                val loaded = loadRole(ChatApi(base, newToken, profile.id.takeUnless { it == primary.id }),
                    profile, base, state.value.chatFontSize)
                token = newToken
                requiresPairing = false
                primaryId = primary.id
                _roles.value = profiles
                prefs.edit {
                    putString("address", base)
                    putString("token", token)
                    putString("active_role", profile.id)
                }
                (roleStates.values + state.value).forEach {
                    it.attachment?.file?.delete()
                    it.failed?.attachment?.file?.delete()
                }
                roleStates.clear()
                _state.value = loaded
            } catch (error: Exception) {
                handleError(error, affectConnection = state.value.profile == null || code.isBlank())
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }

    private suspend fun loadRole(client: ChatApi, profile: Profile, address: String, font: Int): ChatState {
        val page = client.messages()
        val portrait = if (profile.hasPortrait) {
            try {
                val bytes = client.portrait()
                withContext(Dispatchers.IO) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }
            } catch (_: IOException) {
                null
            }
        } else null
        return withContext(Dispatchers.IO) {
            ChatState(
                address = address, profile = profile, portrait = portrait,
                messages = page.messages, hasMore = page.hasMore, connected = true, chatFontSize = font,
                bubbleTransparency = prefs.getInt("bubble_transparency", defaultBubbleTransparency)
                    .coerceIn(bubbleTransparencyRange),
                bubbleStyle = savedBubbleStyle(profile.id),
                avatar = BitmapFactory.decodeFile(avatarFile(profile).path),
                customBackground = if (prefs.getBoolean("use_portrait_${profile.id}", false)) null else readSavedBackground(profile),
                croppedPortrait = readSavedBackground(profile, portrait = true),
                showPortrait = prefs.getBoolean("show_background_${profile.id}", prefs.getBoolean("show_portrait", true)),
            )
        }
    }

    fun switchRole(profile: Profile) {
        val current = state.value
        val active = current.profile ?: return
        if (active.id == profile.id || current.busy || current.backgroundBusy || profile !in _roles.value) return
        roleStates[active.id] = current
        val cached = roleStates.remove(profile.id)
        val next = cached ?: ChatState(address = current.address, profile = profile, busy = true, connected = current.connected)
        _state.value = next.copy(chatFontSize = current.chatFontSize, bubbleTransparency = current.bubbleTransparency,
            bubbleStyle = savedBubbleStyle(profile.id))
        prefs.edit { putString("active_role", profile.id) }
        if (cached != null) {
            refresh()
            return
        }
        val client = api(next)
        viewModelScope.launch {
            try {
                val loaded = loadRole(client, profile, current.address, current.chatFontSize)
                updateRole(profile.id) {
                    loaded.copy(chatFontSize = it.chatFontSize, bubbleTransparency = it.bubbleTransparency, bubbleStyle = it.bubbleStyle)
                }
            } catch (error: Exception) {
                handleError(error, roleId = profile.id)
            } finally {
                updateRole(profile.id) { it.copy(busy = false) }
            }
        }
    }

    fun refresh(older: Boolean = false): Job? {
        val current = state.value
        if (current.profile == null || current.busy || current.sending || (older && !current.hasMore)) return null
        _state.update { it.copy(busy = true) }
        return viewModelScope.launch {
            try {
                val page = api().messages(if (older) current.messages.firstOrNull()?.id else null)
                val pending = state.value.pendingTurn
                val arrived = pending != null && page.messages.any { it.requestId == pending.id }
                _state.update {
                    it.merge(page, older).copy(
                        connected = true, error = if (arrived || it.failed == null) null else it.error,
                        pendingTurn = if (arrived) null else it.pendingTurn,
                        failed = if (arrived) null else it.failed,
                    )
                }
                if (arrived) pending?.attachment?.file?.delete()
            } catch (error: Exception) {
                handleError(error)
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }

    private fun ChatState.merge(page: HistoryPage, older: Boolean): ChatState {
        if (!older && !page.hasMore) return copy(messages = page.messages, hasMore = false)
        val firstId = page.messages.firstOrNull()?.id
        val keepOld = older || (firstId != null && messages.any { it.id >= firstId })
        val retained = when {
            older -> messages
            keepOld && firstId != null -> messages.filter { it.id < firstId }
            else -> emptyList()
        }
        return copy(
            messages = (retained + page.messages).associateBy { it.id }.values.sortedBy { it.id },
            hasMore = if (!older && keepOld) hasMore else page.hasMore,
        )
    }

    fun deleteMessage(id: Long) {
        val current = state.value
        if (current.busy || current.sending || current.messages.none { it.id == id }) return
        _state.update { it.copy(busy = true) }
        viewModelScope.launch {
            try {
                api().deleteMessage(id)
                _state.update { it.copy(messages = it.messages.filterNot { message -> message.id == id }) }
            } catch (error: Exception) {
                if (error is RequestError && error.status == 404) {
                    _state.update { it.copy(error = "请重启电脑端服务以启用消息删除") }
                } else {
                    handleError(error)
                }
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }

    fun deleteCommandLine(id: String, isResult: Boolean) {
        _state.update { state ->
            state.copy(commandExchanges = state.commandExchanges.map { exchange ->
                if (exchange.turn.id != id) exchange
                else if (isResult) exchange.copy(showResult = false)
                else exchange.copy(showCommand = false)
            })
        }
    }

    fun choose(kind: String, uri: Uri) {
        val id = state.value.profile?.id ?: return
        viewModelScope.launch {
            try {
                val item = withContext(Dispatchers.IO) { copyAttachment(kind, uri) }
                val chat = roleState(id)
                if (chat == null) {
                    item.file.delete()
                    return@launch
                }
                chat.attachment?.file?.delete()
                updateRole(id) { it.copy(attachment = item, error = null) }
            } catch (error: Exception) {
                handleError(error, affectConnection = false, roleId = id)
            }
        }
    }

    private fun copyAttachment(kind: String, uri: Uri): Attachment {
        val resolver = app.contentResolver
        val mime = resolver.getType(uri).orEmpty().lowercase()
        val allowed = if (kind == "image") setOf("image/jpeg", "image/png", "image/webp", "image/gif")
            else setOf("video/mp4", "video/quicktime", "video/webm")
        if (mime !in allowed) throw IOException("此媒体格式暂不支持")
        val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: if (kind == "image") "图片" else "视频"
        val target = File.createTempFile("upload-", ".media", app.cacheDir)
        try {
            val limit = if (kind == "image") 12 * 1024 * 1024 else 100 * 1024 * 1024
            val stream = resolver.openInputStream(uri) ?: throw IOException("无法打开附件")
            stream.use { source ->
                target.outputStream().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    var size = 0
                    while (true) {
                        val n = source.read(buffer)
                        if (n < 0) break
                        size += n
                        if (size > limit) throw IOException("附件太大")
                        output.write(buffer, 0, n)
                    }
                    if (size == 0) throw IOException("附件为空")
                }
            }
            return Attachment(target, name, mime, kind)
        } catch (error: Exception) {
            target.delete()
            throw error
        }
    }

    fun removeAttachment() {
        state.value.attachment?.file?.delete()
        _state.update { it.copy(attachment = null) }
    }

    fun upload(text: String, recording: File? = null): Boolean {
        val current = state.value
        if (current.profile == null || current.busy || current.sending || current.failed != null) {
            recording?.delete()
            return false
        }
        val media = if (recording == null) current.attachment else Attachment(recording, "语音", "audio/mp4", "voice")
        if (text.isBlank() && media == null) return false
        if (media != null && text.toByteArray().size > 4800) {
            _state.update { it.copy(error = "附件附言太长，请缩短后重试") }
            return false
        }
        if (recording == null) _state.update { it.copy(attachment = null) }
        send(Outgoing(UUID.randomUUID().toString(), text.trim(), media))
        return true
    }

    fun retry() { state.value.failed?.let { if (!state.value.sending && !state.value.busy) send(it) } }

    fun discardFailed() {
        state.value.failed?.attachment?.file?.delete()
        _state.update { it.copy(failed = null, pendingTurn = null, error = null) }
    }

    private fun send(turn: Outgoing) {
        val chat = state.value
        val id = chat.profile?.id ?: return
        val client = api(chat)
        val anchor = chat.messages.lastOrNull()?.id ?: 0
        _state.update { it.copy(sending = true, pendingTurn = turn, failed = null, error = null) }
        _sendingRoles.update { it + id }
        viewModelScope.launch {
            try {
                if (turn.isCommand()) {
                    val result = client.command(turn)
                    updateRole(id) {
                        it.copy(connected = true, pendingTurn = null, commandExchanges =
                            (it.commandExchanges + CommandExchange(turn, result.reply, anchor)).takeLast(20))
                    }
                    if (result.compressed) {
                        try {
                            val page = client.messages()
                            updateRole(id) { it.copy(messages = page.messages, hasMore = page.hasMore) }
                        } catch (error: Exception) {
                            handleError(error, roleId = id)
                        }
                    }
                } else {
                    ReplyService.send(app, chat.profile, client, turn)
                    updateRole(id) { it.copy(connected = true) }
                    turn.attachment?.file?.delete()
                    try {
                        val page = client.messages()
                        updateRole(id) { it.merge(page, older = false).copy(connected = true, pendingTurn = null) }
                    } catch (error: Exception) {
                        handleError(error, roleId = id)
                    }
                }
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                updateRole(id) { it.copy(failed = turn) }
                if (turn.isCommand() && error is RequestError && error.status == 404) {
                    updateRole(id) { it.copy(error = "请重启电脑端服务以启用聊天命令") }
                } else {
                    handleError(error, roleId = id)
                }
            } finally {
                updateRole(id) { it.copy(sending = false) }
                _sendingRoles.update { it - id }
            }
        }
    }


    fun previewAvatar(uri: Uri) {
        val profile = state.value.profile ?: return
        if (state.value.avatarBusy) return
        updateRole(profile.id) { it.copy(avatarBusy = true, avatarError = null) }
        viewModelScope.launch {
            try {
                val image = withContext(Dispatchers.IO) { readBackgroundImage(app.contentResolver, uri) }
                updateRole(profile.id) { it.copy(avatarDraft = image) }
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                updateRole(profile.id) { it.copy(avatarError = "无法读取头像，请重新选图") }
            } finally {
                updateRole(profile.id) { it.copy(avatarBusy = false) }
            }
        }
    }

    fun clearAvatarDraft() {
        if (!state.value.avatarBusy) _state.update { it.copy(avatarDraft = null, avatarError = null) }
    }

    internal fun saveAvatar(frame: IntSize, crop: BackgroundCrop) {
        val source = state.value.avatarDraft ?: return
        val profile = state.value.profile ?: return
        if (state.value.avatarBusy) return
        updateRole(profile.id) { it.copy(avatarBusy = true, avatarError = null) }
        viewModelScope.launch {
            try {
                val display = withContext(Dispatchers.IO) {
                    val cropped = cropBackground(source, frame, crop)
                    val file = AtomicFile(avatarFile(profile))
                    val stream = file.startWrite()
                    try {
                        if (!cropped.compress(Bitmap.CompressFormat.JPEG, 90, stream)) throw IOException("无法保存头像")
                        file.finishWrite(stream)
                    } catch (error: Exception) {
                        file.failWrite(stream)
                        throw error
                    }
                    cropped
                }
                updateRole(profile.id) { it.copy(avatar = display, avatarDraft = null) }
            } catch (error: Exception) {
                if (error is CancellationException) throw error
                updateRole(profile.id) { it.copy(avatarError = "无法保存头像，请重试") }
            } finally {
                updateRole(profile.id) { it.copy(avatarBusy = false) }
            }
        }
    }

    fun openMedia(id: String, open: (File, String) -> Unit) {
        val chat = state.value
        val profile = chat.profile ?: return
        val client = api(chat)
        viewModelScope.launch {
            try {
                val directory = withContext(Dispatchers.IO) {
                    File(mediaDirectory, profile.id).apply { mkdirs() }
                }
                val (file, mime) = client.download(id, directory)
                if (state.value.profile?.id == profile.id) open(file, mime)
            } catch (error: Exception) {
                handleError(error, roleId = profile.id)
            }
        }
    }

    internal suspend fun loadReplySticker(messageId: Long): File {
        val chat = state.value
        val profile = checkNotNull(chat.profile)
        val directory = withContext(Dispatchers.IO) {
            File(mediaDirectory, "${profile.id}-stickers").apply { mkdirs() }
        }
        return api(chat).downloadSticker(messageId, directory)
    }
}
