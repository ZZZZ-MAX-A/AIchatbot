package local.aichatbot.mobile

import android.graphics.ImageDecoder
import android.graphics.drawable.Animatable
import android.graphics.drawable.Drawable
import android.os.Build
import android.widget.ImageView
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
internal fun ReplySticker(messageId: Long, model: ChatModel) {
    var sticker by remember(messageId) { mutableStateOf<Drawable?>(null) }
    var failed by remember(messageId) { mutableStateOf(false) }
    LaunchedEffect(messageId, model) {
        try {
            val file = model.loadReplySticker(messageId)
            sticker = withContext(Dispatchers.IO) {
                if (Build.VERSION.SDK_INT >= 28) ImageDecoder.decodeDrawable(ImageDecoder.createSource(file))
                else Drawable.createFromPath(file.path)
            }
            failed = sticker == null
        } catch (_: IOException) {
            failed = true
        }
    }
    val drawable = sticker
    if (drawable != null) {
        AndroidView(
            factory = { ImageView(it).apply { scaleType = ImageView.ScaleType.FIT_CENTER } },
            modifier = Modifier.size(112.dp),
            update = { view ->
                view.contentDescription = "角色表情"
                if (view.drawable !== drawable) view.setImageDrawable(drawable)
                (drawable as? Animatable)?.start()
            },
            onRelease = { view ->
                (view.drawable as? Animatable)?.stop()
                view.setImageDrawable(null)
            },
        )
    } else if (failed) {
        Text("表情加载失败")
    }
}
