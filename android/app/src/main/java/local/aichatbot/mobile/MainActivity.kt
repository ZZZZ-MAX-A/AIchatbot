package local.aichatbot.mobile

import android.Manifest
import android.content.ClipData
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.focus.FocusManager
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.unit.IntSize
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.io.File
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.roundToInt
import kotlinx.coroutines.launch

private val paper = Color(0xfffffaf7)
private val ink = Color(0xff302328)
private val wine = Color(0xff794653)
private val rose = Color(0xfff4dfe3)
private val line = Color(0xffecdcd9)
private val muted = Color(0xff755e65)

class MainActivity : ComponentActivity() {
    private lateinit var model: ChatModel

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        model = ViewModelProvider(this)[ChatModel::class.java]
        if (savedInstanceState == null) openReply(intent)
        enableEdgeToEdge()
        setContent {
            MaterialTheme(colorScheme = lightColorScheme(
                primary = wine, onPrimary = Color.White, background = paper, surface = paper,
                onSurface = ink, surfaceVariant = rose, outline = line, onSurfaceVariant = muted,
            )) {
                val configuration = LocalConfiguration.current
                val windowSize = remember(configuration) { backgroundWindowSize() }
                ChatApp(model, windowSize)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        openReply(intent)
    }

    override fun onResume() {
        super.onResume()
        model.enterForeground()
    }

    override fun onPause() {
        model.leaveForeground()
        super.onPause()
    }

    private fun openReply(intent: Intent) {
        intent.getStringExtra(ReplyService.EXTRA_ROLE)?.let(model::openReply)
    }

    @Suppress("DEPRECATION")
    private fun backgroundWindowSize(): IntSize {
        if (Build.VERSION.SDK_INT >= 30) {
            val bounds = windowManager.currentWindowMetrics.bounds
            return IntSize(bounds.width(), bounds.height())
        }
        val size = android.graphics.Point()
        windowManager.defaultDisplay.getRealSize(size)
        return IntSize(size.x, size.y)
    }
}

@Composable
private fun ChatApp(model: ChatModel, windowSize: IntSize) {
    val state by model.state.collectAsStateWithLifecycle()
    val roles by model.roles.collectAsStateWithLifecycle()
    val sendingRoles by model.sendingRoles.collectAsStateWithLifecycle()
    val roleUiState = rememberSaveableStateHolder()
    val context = LocalContext.current
    var settings by rememberSaveable { mutableStateOf(false) }
    var connectionSettings by rememberSaveable { mutableStateOf(false) }
    val avatarPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) {
        if (it != null) model.previewAvatar(it)
    }
    val backgroundPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) {
        if (it != null) model.pickBackground(it)
    }
    val source = if (state.showPortrait && state.profile != null) {
        state.customBackground ?: state.croppedPortrait ?: state.portrait
    } else null
    val alignTop = state.customBackground == null && state.croppedPortrait == null
    val wallpaper = remember(source, windowSize, alignTop) {
        source?.let { ChatWallpaper(it, windowSize, alignTop) }
    }
    val cropSource = state.backgroundDraft
    val avatarSource = state.avatarDraft
    LaunchedEffect(cropSource) {
        if (cropSource != null) settings = false
    }
    BackHandler(enabled = cropSource != null) { model.cancelBackgroundCrop() }
    BackHandler(enabled = avatarSource != null) { model.clearAvatarDraft() }
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(state.profile?.id) {
        if (Build.VERSION.SDK_INT >= 33 && state.profile != null) {
            val preferences = context.getSharedPreferences("lan-chat", 0)
            if (!preferences.getBoolean("asked_for_notifications", false) &&
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                preferences.edit().putBoolean("asked_for_notifications", true).apply()
                notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }
    Surface(Modifier.fillMaxSize()) {
        Box {
            if (wallpaper != null) {
                Canvas(Modifier.matchParentSize().clipToBounds()) { with(wallpaper) { paint() } }
            }
            val bars = WindowInsets.systemBars.union(WindowInsets.displayCutout)
            Box(Modifier.align(Alignment.TopCenter).fillMaxWidth().windowInsetsTopHeight(bars).background(paper))
            Box(Modifier.align(Alignment.BottomCenter).fillMaxWidth().windowInsetsBottomHeight(bars).background(paper))
            val insets = bars.union(WindowInsets.ime)
            Column(Modifier.fillMaxSize().windowInsetsPadding(insets)) {
                val profile = state.profile
                if (profile == null) {
                    Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
                        ConnectionForm(state) { address, code -> model.connect(address, code) }
                    }
                } else {
                    roleUiState.SaveableStateProvider("${state.address}:${profile.id}") {
                        ChatScreen(
                        state, profile, model, wallpaper, roles, sendingRoles, onSettings = { settings = true },
                        onAvatar = { avatarPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
                        onOpen = { id ->
                            model.openMedia(id) { file, mime ->
                                val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", file)
                                context.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
                                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
                            }
                        },
                        )
                    }
                }
            }
            if (cropSource != null) {
                Surface(Modifier.matchParentSize()) {
                    BackgroundCropScreen(
                        cropSource, windowSize, state.backgroundBusy, state.backgroundError,
                        initial = if (state.editingPortrait) state.profile?.let(model::portraitCrop)
                            ?: BackgroundCrop() else BackgroundCrop(),
                        cancel = model::cancelBackgroundCrop, save = model::saveBackground,
                    )
                }
            }
            if (avatarSource != null) {
                Surface(Modifier.matchParentSize()) {
                    BackgroundCropScreen(
                        avatarSource, IntSize(384, 384), state.avatarBusy, state.avatarError,
                        avatar = true, cancel = model::clearAvatarDraft, save = model::saveAvatar,
                    )
                }
            }
        }
    }
    if (settings && cropSource == null && avatarSource == null) {
        ChatSettings(
            state = state,
            onSize = model::setChatFontSize,
            onTransparency = model::setBubbleTransparency,
            onBubbleStyle = model::setBubbleStyle,
            onBackgroundVisibility = model::setBackgroundVisible,
            onPickBackground = {
                backgroundPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
            },
            onResetBackground = model::resetBackground,
            onAdjustPortrait = model::adjustPortrait,
            onConnect = { settings = false; connectionSettings = true },
            onClose = { settings = false },
        )
    }
    if (connectionSettings) {
        AlertDialog(
            onDismissRequest = { if (!state.busy) connectionSettings = false },
            text = { ConnectionForm(state, inDialog = true) { address, code -> model.connect(address, code) } },
            confirmButton = { TextButton(onClick = { connectionSettings = false }, enabled = !state.busy) { Text("完成") } },
        )
    }
}

@Composable
private fun ChatSettings(
    state: ChatState,
    onSize: (Int) -> Unit,
    onTransparency: (Int) -> Unit,
    onBubbleStyle: (BubbleStyle) -> Unit,
    onBackgroundVisibility: (Boolean) -> Unit,
    onPickBackground: () -> Unit,
    onResetBackground: () -> Unit,
    onAdjustPortrait: () -> Unit,
    onConnect: () -> Unit,
    onClose: () -> Unit,
) {
    var bubbleStylesOpen by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("聊天设置") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("聊天字号 · ${state.chatFontSize}")
                Slider(
                    value = state.chatFontSize.toFloat(),
                    onValueChange = {
                        val step = ((it - chatFontSizes.first) / chatFontSizes.step).roundToInt()
                        onSize(chatFontSizes.first + step * chatFontSizes.step)
                    },
                    valueRange = chatFontSizes.first.toFloat()..chatFontSizes.last.toFloat(),
                    steps = chatFontSizes.count() - 2,
                    modifier = Modifier.semantics { contentDescription = "聊天字号" },
                )
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(state.profile?.let { "${it.name}的气泡样式" } ?: "气泡样式", Modifier.weight(1f))
                    Box {
                        TextButton(onClick = { bubbleStylesOpen = true }) {
                            Text(state.bubbleStyle.label)
                            Icon(Icons.Default.ArrowDropDown, contentDescription = "选择气泡样式")
                        }
                        DropdownMenu(expanded = bubbleStylesOpen, onDismissRequest = { bubbleStylesOpen = false }) {
                            for (style in BubbleStyle.entries) {
                                DropdownMenuItem(
                                    text = { Text(style.label) },
                                    trailingIcon = if (state.bubbleStyle == style) {
                                        { Icon(Icons.Default.Check, contentDescription = "已选择") }
                                    } else null,
                                    onClick = { onBubbleStyle(style); bubbleStylesOpen = false },
                                )
                            }
                        }
                    }
                }
                Text("气泡透明度 · ${state.bubbleTransparency}%")
                Slider(
                    value = state.bubbleTransparency.toFloat(),
                    onValueChange = { onTransparency(it.roundToInt()) },
                    valueRange = bubbleTransparencyRange.first.toFloat()..bubbleTransparencyRange.last.toFloat(),
                    modifier = Modifier.semantics { contentDescription = "气泡透明度" },
                )
                Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(13.dp)).background(line)) {
                    val previewBackground = state.customBackground ?: state.croppedPortrait ?: state.portrait
                    if (state.showPortrait && previewBackground != null) {
                        Image(previewBackground.asImageBitmap(), contentDescription = null,
                            modifier = Modifier.matchParentSize(), contentScale = ContentScale.Crop)
                    }
                    Column(Modifier.fillMaxWidth().padding(8.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Avatar(state.avatar, chatAvatarSize)
                            ChatBubble(state.bubbleStyle, false, state.bubbleTransparency) {
                                Text("下次再接着聊。", style = chatTextStyle(state.chatFontSize))
                            }
                        }
                        Box(Modifier.align(Alignment.End)) {
                            ChatBubble(state.bubbleStyle, true, state.bubbleTransparency) {
                                Text("好呀！", style = chatTextStyle(state.chatFontSize))
                            }
                        }
                    }
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("聊天背景", Modifier.weight(1f))
                    Switch(checked = state.showPortrait, onCheckedChange = onBackgroundVisibility,
                        modifier = Modifier.semantics { contentDescription = "显示聊天背景" })
                }
                Text(if (state.customBackground != null) "当前使用自定义图片" else "当前使用默认立绘",
                    style = MaterialTheme.typography.bodySmall, color = muted)
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TextButton(onClick = onPickBackground, enabled = !state.backgroundBusy) {
                        Text(if (state.backgroundBusy) "正在读取…" else "从相册选择")
                    }
                    if (state.customBackground != null || state.croppedPortrait != null) {
                        TextButton(onClick = onResetBackground, enabled = !state.backgroundBusy) { Text("恢复默认") }
                    }
                }
                if (state.portrait != null) {
                    TextButton(onClick = onAdjustPortrait, enabled = !state.backgroundBusy) { Text("调整立绘位置") }
                }
                if (state.backgroundError != null) Text(state.backgroundError, color = MaterialTheme.colorScheme.error)
                TextButton(onClick = onConnect) { Text("连接设置") }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text("完成") } },
    )
}

@Composable
private fun chatTextStyle(size: Int): TextStyle =
    MaterialTheme.typography.bodyMedium.copy(fontSize = size.sp, lineHeight = (size * 1.4).sp)

private const val chatAvatarSize = 44

@Composable
private fun ConnectionForm(state: ChatState, inDialog: Boolean = false, connect: (String, String) -> Unit) {
    var address by rememberSaveable(state.address) { mutableStateOf(state.address) }
    var code by rememberSaveable { mutableStateOf("") }
    val focus = LocalFocusManager.current
    Column(Modifier.fillMaxWidth().widthIn(max = 420.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Text("连接电脑", style = MaterialTheme.typography.headlineSmall)
        if (!inDialog) Text("让手机和电脑连到同一个网络，也可以让电脑连接手机热点。", color = muted)
        OutlinedTextField(address, { address = it }, label = { Text("服务器地址") },
            placeholder = { Text("192.168.1.20:8091") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
        OutlinedTextField(code, { code = it }, label = { Text("配对码") },
            visualTransformation = PasswordVisualTransformation(), singleLine = true, modifier = Modifier.fillMaxWidth())
        state.error?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
        Button(onClick = { focus.clearFocus(); connect(address, code) },
            enabled = !state.busy && address.isNotBlank() && (code.isNotBlank() || address == state.address),
            modifier = Modifier.fillMaxWidth()) {
            Text(if (state.busy) "正在连接…" else "连接")
        }
    }
}

@Composable
private fun Avatar(bitmap: Bitmap?, size: Int) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(wine), contentAlignment = Alignment.Center) {
        if (bitmap == null) Icon(Icons.Default.LocalFlorist, null, tint = Color.White, modifier = Modifier.size((size / 2).dp))
        else Image(bitmap.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
    }
}

@Composable
private fun ColumnScope.ChatScreen(
    state: ChatState, profile: Profile, model: ChatModel, wallpaper: ChatWallpaper?,
    roles: List<Profile>, sendingRoles: Set<String>, onSettings: () -> Unit,
    onAvatar: () -> Unit, onOpen: (String) -> Unit,
) {
    var avatarDialog by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(state.avatarDraft) {
        if (state.avatarDraft != null) avatarDialog = false
    }
    var searchOpen by rememberSaveable { mutableStateOf(false) }
    var rolesOpen by remember { mutableStateOf(false) }
    var deleteLine by remember(profile.id) { mutableStateOf<ChatLine?>(null) }
    val allowDelete = !state.busy && !state.sending
    val list = rememberLazyListState()
    val newest = state.messages.lastOrNull()?.id
    val lastCommand = state.commandExchanges.lastOrNull()?.turn?.id
    val conversation = remember(state.messages, state.commandExchanges) {
        (state.messages.map { ChatLine(it.id, it) } + state.commandExchanges.flatMap { command ->
            buildList {
                if (command.showCommand) add(ChatLine(
                    "command-${command.turn.id}", ChatMessage(0, "user", command.turn.text, "", "text", ""),
                    command.afterMessageId, commandId = command.turn.id,
                ))
                if (command.showResult) add(ChatLine(
                    "result-${command.turn.id}", ChatMessage(0, "assistant", command.result, "", "text", ""),
                    command.afterMessageId, status = "命令结果", commandId = command.turn.id,
                ))
            }
        }).sortedBy { it.anchor }.asReversed()
    }
    LaunchedEffect(newest, state.pendingTurn?.id, lastCommand) {
        if (newest != null || state.pendingTurn != null || lastCommand != null) list.scrollToItem(0)
    }
    LaunchedEffect(list, state.hasMore, searchOpen) {
        if (state.hasMore && !searchOpen) {
            snapshotFlow { list.layoutInfo.visibleItemsInfo.any { it.key == "older-messages" } }
                .collect { if (it) model.refresh(older = true) }
        }
    }
    if (searchOpen) {
        val client = remember(state.address, profile.id) { model.historyClient() }
        Surface(Modifier.fillMaxSize(), color = paper) {
            HistorySearch(client, profile.name, onClose = { searchOpen = false }, onOpenMedia = onOpen)
        }
        return
    }
    Row(Modifier.fillMaxWidth().background(paper).padding(horizontal = 12.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box {
            IconButton(onClick = { rolesOpen = true }, modifier = Modifier.semantics { contentDescription = "切换角色" }) {
                Avatar(state.avatar, 42)
            }
            DropdownMenu(expanded = rolesOpen, onDismissRequest = { rolesOpen = false }) {
                roles.forEach { role ->
                    DropdownMenuItem(
                        text = { Text(if (role.id in sendingRoles) "${role.name} · 回复中" else role.name) },
                        trailingIcon = if (role.id == profile.id) ({ Icon(Icons.Default.Check, "当前角色") }) else null,
                        enabled = role.id != profile.id && !state.busy && !state.backgroundBusy,
                        onClick = { rolesOpen = false; model.switchRole(role) },
                    )
                }
                HorizontalDivider()
                DropdownMenuItem(text = { Text("更换当前角色头像") }, onClick = {
                    rolesOpen = false
                    avatarDialog = true
                })
            }
        }
        Column(Modifier.weight(1f).padding(start = 9.dp)) {
            Text(profile.name, style = MaterialTheme.typography.titleMedium)
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                Box(Modifier.size(6.dp).clip(CircleShape).background(if (state.connected) Color(0xff548064) else muted))
                Text(if (state.connected) "已连接本机" else "电脑未连接", color = muted, style = MaterialTheme.typography.labelSmall)
            }
        }
        IconButton(onClick = { searchOpen = true }) { Icon(Icons.Default.Search, "查找聊天记录") }
        IconButton(onClick = { model.refresh() }, enabled = !state.busy && !state.sending) { Icon(Icons.Default.Refresh, "刷新聊天") }
        IconButton(onClick = onSettings) { Icon(Icons.Default.Settings, "聊天设置") }
    }
    Box(Modifier.weight(1f).fillMaxWidth().graphicsLayer {
        // Composite long, frosted bubbles inside the scrolling viewport.
        compositingStrategy = CompositingStrategy.Offscreen
        clip = true
    }) {
        LazyColumn(state = list, reverseLayout = true, modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(vertical = 12.dp, horizontal = 14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (state.sending) item("reply-progress") {
                val label = if (state.pendingTurn?.isCommand() == true) "正在执行命令…" else "正在等待回复…"
                Text(label, Modifier.background(paper.copy(alpha = .88f), CircleShape)
                    .padding(horizontal = 8.dp, vertical = 3.dp), color = ink, style = MaterialTheme.typography.bodySmall)
            }
            state.pendingTurn?.let { turn ->
                item("pending-${turn.id}") {
                    val attachmentLabel = when (turn.attachment?.kind) {
                        "image" -> "图片"
                        "video" -> "视频"
                        "voice" -> "语音"
                        else -> ""
                    }
                    val text = listOf(attachmentLabel, turn.text).filter { it.isNotBlank() }.joinToString("\n")
                    MessageRow(
                        ChatMessage(0, "user", text, "", "text", ""),
                        state.avatar, state.chatFontSize, wallpaper, state.bubbleTransparency, state.bubbleStyle, onOpen,
                        status = if (state.failed != null) "发送未确认" else "发送中",
                        onDelete = if (state.failed != null && allowDelete) model::discardFailed else null,
                    )
                }
            }
            items(conversation, key = { it.key }) { line ->
                MessageRow(line.message, state.avatar, state.chatFontSize, wallpaper, state.bubbleTransparency, state.bubbleStyle, onOpen,
                    sticker = line.message.stickerId?.let { id -> { ReplySticker(id, model) } },
                    status = line.status, onDelete = if (allowDelete) ({ deleteLine = line }) else null)
            }
            if (state.hasMore) item("older-messages") {
                Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    TextButton(onClick = { model.refresh(true) }, enabled = !state.busy,
                        colors = ButtonDefaults.textButtonColors(containerColor = paper.copy(alpha = .92f))) {
                        Text(if (state.busy) "正在加载…" else "加载更早的消息")
                    }
                }
            }
        }
    }
    if (state.error != null) {
        Row(Modifier.fillMaxWidth().background(paper.copy(alpha = .94f)).padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text(state.error, Modifier.weight(1f), color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
            if (state.failed != null) {
                TextButton(onClick = model::retry, enabled = !state.busy) { Text("重试") }
                IconButton(onClick = model::discardFailed) { Icon(Icons.Default.Close, "丢弃失败消息") }
            } else {
                IconButton(onClick = model::dismissError) { Icon(Icons.Default.Close, "关闭提示") }
            }
        }
    }
    Surface(color = paper) { Composer(state, model) }
    deleteLine?.let { selected ->
        AlertDialog(
            onDismissRequest = { deleteLine = null },
            title = { Text("删除这条消息？") },
            text = {
                Text(if (selected.commandId == null) "这条原文会从共用的聊天记录中删除。已压缩的摘要和长期记忆会保留。"
                    else "这条内容会从当前聊天界面移除。")
            },
            confirmButton = {
                TextButton(enabled = allowDelete, onClick = {
                    deleteLine = null
                    val commandId = selected.commandId
                    if (commandId == null) model.deleteMessage(selected.message.id)
                    else model.deleteCommandLine(commandId, selected.message.role == "assistant")
                }) { Text("删除") }
            },
            dismissButton = { TextButton(onClick = { deleteLine = null }) { Text("取消") } },
        )
    }
    if (avatarDialog && state.avatarDraft == null) {
        val close = { model.clearAvatarDraft(); avatarDialog = false }
        AlertDialog(
            onDismissRequest = { if (!state.avatarBusy) close() },
            title = { Text("角色头像") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Avatar(state.avatar, 64)
                        TextButton(onClick = onAvatar, enabled = !state.avatarBusy) {
                            Text(if (state.avatarBusy) "正在读取…" else "从相册选择")
                        }
                    }
                    state.avatarError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = { TextButton(onClick = close, enabled = !state.avatarBusy) { Text("关闭") } },
        )
    }
}

private data class ChatLine(
    val key: Any, val message: ChatMessage, val anchor: Long = message.id, val status: String? = null,
    val commandId: String? = null,
)

@Composable
private fun MessageRow(
    message: ChatMessage, avatar: Bitmap?, fontSize: Int, wallpaper: ChatWallpaper?, transparency: Int,
    bubbleStyle: BubbleStyle,
    open: (String) -> Unit,
    status: String? = null, onDelete: (() -> Unit)? = null,
    sticker: (@Composable () -> Unit)? = null,
) {
    val mine = message.role == "user"
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    var menuOpen by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Top) {
        if (!mine) {
            Avatar(avatar, chatAvatarSize)
            Spacer(Modifier.width(7.dp))
        }
        Column(Modifier.fillMaxWidth(.83f), horizontalAlignment = if (mine) Alignment.End else Alignment.Start) {
            Box {
                val canOpen = message.media.isNotEmpty()
                val canCopy = message.text.isNotBlank()
                val canShowMenu = canCopy || onDelete != null
                val gesture = if (canOpen || canShowMenu) Modifier.combinedClickable(
                    onClick = { if (canOpen) open(message.media) },
                    onLongClick = if (canShowMenu) ({ menuOpen = true }) else null,
                    onLongClickLabel = "消息操作",
                ) else Modifier
                ChatBubble(bubbleStyle, mine, transparency, wallpaper, gesture) {
                    if (canOpen) {
                        val label = when (message.kind) { "image" -> "查看图片"; "video" -> "播放视频"; else -> "播放语音" }
                        Text(label, color = wine, style = MaterialTheme.typography.labelLarge,
                            modifier = Modifier.padding(vertical = 4.dp))
                    }
                    if (canCopy) Text(message.text, style = chatTextStyle(fontSize))
                    sticker?.invoke()
                }
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    if (canCopy) DropdownMenuItem(text = { Text("复制") }, onClick = {
                        menuOpen = false
                        scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("聊天消息", message.text))) }
                    })
                    if (onDelete != null) DropdownMenuItem(text = { Text("删除") }, onClick = {
                        menuOpen = false
                        onDelete()
                    })
                }
            }
            val time = remember(message.time) {
                runCatching { OffsetDateTime.parse(message.time).atZoneSameInstant(ZoneId.systemDefault())
                    .format(DateTimeFormatter.ofPattern("MM-dd HH:mm")) }.getOrDefault("")
            }
            val footer = status ?: time
            if (footer.isNotEmpty()) {
                val timeModifier = if (wallpaper != null) Modifier.background(paper.copy(alpha = .86f), CircleShape)
                    .padding(horizontal = 4.dp) else Modifier
                Text(footer, timeModifier, color = muted, style = MaterialTheme.typography.labelSmall)
            }
        }
    }
}

@Composable
private fun Composer(state: ChatState, model: ChatModel) {
    var draft by rememberSaveable(state.address, state.profile?.name) { mutableStateOf("") }
    var voice by rememberSaveable { mutableStateOf(false) }
    var panel by rememberSaveable { mutableStateOf(false) }
    var hint by remember { mutableStateOf("") }
    val context = LocalContext.current
    val keyboard = LocalSoftwareKeyboardController.current
    val focus = LocalFocusManager.current
    val owner = LocalLifecycleOwner.current
    val recorder = remember(context) { PressRecorder(context) }
    val allowed = !state.sending && !state.busy && state.failed == null
    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) {
        if (it != null) model.choose("image", it)
    }
    val videoPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) {
        if (it != null) model.choose("video", it)
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        hint = if (it) "按住说话" else "需要麦克风权限才能录音"
    }
    DisposableEffect(owner, recorder) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) { recorder.finish(false); hint = "" }
        }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer); recorder.finish(false) }
    }
    HorizontalDivider(color = line)
    Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 7.dp)) {
        state.attachment?.let {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(it.name, Modifier.weight(1f).padding(start = 8.dp), maxLines = 1)
                IconButton(onClick = model::removeAttachment) { Icon(Icons.Default.Close, "移除附件") }
            }
        }
        if (hint.isNotEmpty()) Text(hint, Modifier.align(Alignment.CenterHorizontally), color = muted,
            style = MaterialTheme.typography.labelMedium)
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = {
                if (voice) recorder.finish(false)
                voice = !voice
                panel = false
                hint = ""
                closeKeyboard(focus) { keyboard?.hide() }
            }) { Icon(if (voice) Icons.Default.Keyboard else Icons.Default.Mic, if (voice) "切回文字" else "切换语音") }
            if (voice) {
                val shape = RoundedCornerShape(15.dp)
                Box(
                    Modifier.weight(1f).height(50.dp).clip(shape).background(if (hint.isBlank()) Color.White else rose)
                        .semantics { contentDescription = "按住说话，向上滑取消" }
                        .pointerInput(allowed) {
                            awaitEachGesture {
                                val down = awaitFirstDown()
                                if (!allowed) return@awaitEachGesture
                                if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                                    permission.launch(Manifest.permission.RECORD_AUDIO)
                                    return@awaitEachGesture
                                }
                                if (!recorder.start()) {
                                    hint = "麦克风暂时不可用"
                                    return@awaitEachGesture
                                }
                                hint = "正在录音 · 上滑取消"
                                var keep = false
                                try {
                                    val cancelDistance = 52.dp.toPx()
                                    while (true) {
                                        val change = awaitPointerEvent().changes.firstOrNull { it.id == down.id } ?: break
                                        val cancel = down.position.y - change.position.y >= cancelDistance
                                        hint = if (cancel) "松开取消" else "正在录音 · 上滑取消"
                                        change.consume()
                                        if (!change.pressed) { keep = !cancel; break }
                                    }
                                } finally {
                                    val file = recorder.finish(keep)
                                    hint = when { file != null -> ""; keep -> "说话时间太短"; else -> "已取消" }
                                    if (file != null) model.upload("", recording = file)
                                }
                            }
                        },
                    contentAlignment = Alignment.Center,
                ) { Text("按住说话", color = if (allowed) wine else muted) }
            } else {
                OutlinedTextField(
                    draft, { if (it.length <= 4000) draft = it },
                    Modifier.weight(1f).onFocusChanged { if (it.isFocused) panel = false },
                    placeholder = { Text("给${state.profile?.name.orEmpty()}发消息", maxLines = 1) },
                    textStyle = chatTextStyle(state.chatFontSize),
                    shape = RoundedCornerShape(15.dp), maxLines = 4,
                )
            }
            IconButton(onClick = { panel = !panel; if (panel) closeKeyboard(focus) { keyboard?.hide() } }) {
                Icon(if (panel) Icons.Default.RemoveCircleOutline else Icons.Default.AddCircleOutline, if (panel) "收起附件" else "添加附件")
            }
            if (!voice || state.attachment != null) {
                FilledIconButton(onClick = {
                    if (model.upload(if (voice) "" else draft)) { if (!voice) draft = ""; panel = false }
                }, enabled = allowed && (draft.isNotBlank() || state.attachment != null)) {
                    Icon(Icons.Default.ArrowUpward, "发送消息")
                }
            }
        }
        if (panel) {
            Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                OutlinedButton(onClick = {
                    panel = false
                    imagePicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                }, modifier = Modifier.weight(1f)) { Icon(Icons.Default.Image, null); Spacer(Modifier.width(6.dp)); Text("图片") }
                OutlinedButton(onClick = {
                    panel = false
                    videoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.VideoOnly))
                }, modifier = Modifier.weight(1f)) { Icon(Icons.Default.Videocam, null); Spacer(Modifier.width(6.dp)); Text("视频") }
            }
        }
    }
}

private fun closeKeyboard(focus: FocusManager, hide: () -> Unit) {
    focus.clearFocus()
    hide()
}

private class PressRecorder(private val context: android.content.Context) {
    private var recorder: MediaRecorder? = null
    private var file: File? = null
    private var startedAt = 0L

    @Suppress("DEPRECATION")
    fun start(): Boolean {
        if (recorder != null) return false
        return runCatching {
            val target = File.createTempFile("voice-", ".m4a", context.cacheDir)
            file = target
            val active = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else MediaRecorder()
            recorder = active
            active.setAudioSource(MediaRecorder.AudioSource.MIC)
            active.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            active.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            active.setOutputFile(target.path)
            active.setMaxDuration(59_000)
            active.prepare()
            active.start()
            startedAt = android.os.SystemClock.elapsedRealtime()
        }.isSuccess.also { if (!it) finish(false) }
    }

    fun finish(keep: Boolean): File? {
        val active = recorder
        val target = file
        val elapsed = android.os.SystemClock.elapsedRealtime() - startedAt
        recorder = null
        file = null
        if (active == null) { target?.delete(); return null }
        val complete = runCatching { active.stop() }.isSuccess
        active.release()
        if (keep && complete && elapsed >= 300 && target != null && target.length() > 0) return target
        target?.delete()
        return null
    }
}
