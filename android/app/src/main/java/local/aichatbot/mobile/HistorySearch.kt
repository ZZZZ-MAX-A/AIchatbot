package local.aichatbot.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

private data class HistoryFilter(val keyword: String, val date: LocalDate?)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun HistorySearch(
    client: ChatApi, roleName: String, onClose: () -> Unit, onOpenMedia: (String) -> Unit,
) {
    var keyword by rememberSaveable { mutableStateOf("") }
    var epochDay by rememberSaveable { mutableStateOf<Long?>(null) }
    var dateOpen by rememberSaveable { mutableStateOf(false) }
    var submitted by remember { mutableStateOf<HistoryFilter?>(null) }
    var hits by remember { mutableStateOf<List<ChatMessage>>(emptyList()) }
    var more by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var selection by remember { mutableStateOf<Long?>(null) }
    var context by remember { mutableStateOf<List<ChatMessage>>(emptyList()) }
    val scope = rememberCoroutineScope()
    val focus = LocalFocusManager.current
    val contextScroll = rememberLazyListState()
    val searchScroll = rememberLazyListState()
    val colors = MaterialTheme.colorScheme

    fun showError(failure: Exception) {
        if (failure is CancellationException) throw failure
        error = if (failure is RequestError && failure.status == 404) {
            failure.message?.takeUnless { it == "Not Found" } ?: "请更新并重启电脑端服务"
        } else (failure as? RequestError)?.message ?: "读取失败，请重试"
    }

    fun search(filter: HistoryFilter, before: Long? = null) {
        if (busy) return
        busy = true
        error = null
        if (before == null) {
            submitted = filter
            hits = emptyList()
            more = false
        }
        scope.launch {
            try {
                val page = client.searchHistory(filter.keyword, filter.date, before)
                hits = if (before == null) page.messages.asReversed() else hits + page.messages.asReversed()
                more = page.hasMore
                if (before == null && hits.isNotEmpty()) searchScroll.requestScrollToItem(0)
            } catch (failure: Exception) {
                showError(failure)
            } finally {
                busy = false
            }
        }
    }

    fun locate(message: ChatMessage) {
        if (busy) return
        selection = message.id
        context = emptyList()
        error = null
        busy = true
        scope.launch {
            try {
                context = client.historyAround(message.id).messages
                val index = context.indexOfFirst { it.id == message.id }
                if (index >= 0) contextScroll.requestScrollToItem((index - 2).coerceAtLeast(0))
            } catch (failure: Exception) {
                showError(failure)
            } finally {
                busy = false
            }
        }
    }

    val back: () -> Unit = {
        if (selection == null || busy) onClose()
        else {
            selection = null
            error = null
        }
    }
    BackHandler(enabled = !dateOpen, onBack = back)
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "返回") }
            Text(if (selection == null) "查找" + roleName + "的聊天记录" else "消息上下文",
                style = MaterialTheme.typography.titleMedium)
        }
        if (selection == null) {
            val canSubmit = keyword.isNotBlank() || epochDay != null
            fun submit() {
                if (canSubmit) {
                    focus.clearFocus()
                    search(HistoryFilter(keyword.trim(), epochDay?.let(LocalDate::ofEpochDay)))
                }
            }
            OutlinedTextField(
                value = keyword, onValueChange = { keyword = it.take(200) },
                placeholder = { Text("输入关键词") }, singleLine = true,
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { submit() }),
            )
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(enabled = !busy, onClick = { focus.clearFocus(); dateOpen = true }) {
                    Text(epochDay?.let { LocalDate.ofEpochDay(it).toString() } ?: "选择日期")
                }
                if (epochDay != null) IconButton(onClick = { epochDay = null }) { Icon(Icons.Default.Close, "清除日期") }
                Spacer(Modifier.weight(1f))
                Button(onClick = { submit() }, enabled = canSubmit && !busy) { Text("搜索") }
            }
        }
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        error?.let { Text(it, Modifier.padding(16.dp), color = colors.error) }
        HorizontalDivider()
        val selected = selection
        if (selected != null) {
            LazyColumn(state = contextScroll, modifier = Modifier.weight(1f)) {
                items(context, key = { it.id }) { message ->
                    HistoryItem(message, roleName, selected = message.id == selected,
                        click = if (message.media.isNotBlank()) ({ onOpenMedia(message.media) }) else null)
                }
            }
        } else if (hits.isEmpty()) {
            if (!busy && error == null) {
                Text(if (submitted == null) "可以单独按日期查找，也可以结合关键词。" else "没有找到匹配的聊天记录。",
                    Modifier.padding(16.dp), color = colors.onSurfaceVariant)
            }
        } else {
            LazyColumn(state = searchScroll, modifier = Modifier.weight(1f)) {
                items(hits, key = { it.id }) { message ->
                    HistoryItem(message, roleName, preview = true, click = { locate(message) })
                }
                if (more) item {
                    TextButton(
                        onClick = { submitted?.let { search(it, hits.last().id) } },
                        enabled = !busy,
                        modifier = Modifier.padding(horizontal = 12.dp),
                    ) { Text("加载更多结果") }
                }
            }
        }
    }
    if (dateOpen) {
        val picker = rememberDatePickerState(
            initialSelectedDateMillis = epochDay?.let { LocalDate.ofEpochDay(it).atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli() },
            yearRange = 1900..LocalDate.now().year,
        )
        DatePickerDialog(
            onDismissRequest = { dateOpen = false },
            confirmButton = {
                TextButton(enabled = picker.selectedDateMillis != null, onClick = {
                    val date = picker.selectedDateMillis?.let { Instant.ofEpochMilli(it).atZone(ZoneOffset.UTC).toLocalDate() }
                    epochDay = date?.toEpochDay()
                    dateOpen = false
                    search(HistoryFilter(keyword.trim(), date))
                }) { Text("确定") }
            },
            dismissButton = { TextButton(onClick = { dateOpen = false }) { Text("取消") } },
        ) { DatePicker(state = picker) }
    }
}

@Composable
private fun HistoryItem(
    message: ChatMessage, roleName: String, preview: Boolean = false, selected: Boolean = false, click: (() -> Unit)?,
) {
    val colors = MaterialTheme.colorScheme
    val date = remember(message.time) {
        runCatching {
            OffsetDateTime.parse(message.time).atZoneSameInstant(ZoneId.systemDefault())
                .format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"))
        }.getOrDefault(message.time)
    }
    val mediaLabel = when (message.kind) {
        "image" -> "[图片]"
        "video" -> "[视频]"
        "voice" -> "[语音]"
        else -> ""
    }
    val text = listOf(mediaLabel, message.text).filter(String::isNotBlank).joinToString(" ")
    Surface(color = if (selected) colors.surfaceVariant else colors.surface) {
        Column(Modifier.fillMaxWidth()
            .then(if (click != null) Modifier.clickable(onClick = click) else Modifier)
            .padding(horizontal = 16.dp, vertical = 12.dp)) {
            Text((if (message.role == "user") "你" else roleName) + " · " + date,
                style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
            Text(text, Modifier.padding(top = 4.dp), maxLines = if (preview) 3 else Int.MAX_VALUE,
                overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
        }
    }
    HorizontalDivider()
}
