package local.aichatbot.mobile

import android.graphics.Bitmap
import androidx.compose.runtime.Stable
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.core.graphics.scale
import kotlin.math.max
import kotlin.math.roundToInt

@Stable
internal class ChatWallpaper(bitmap: Bitmap, private val window: IntSize, private val alignTop: Boolean) {
    private val original = bitmap.asImageBitmap()
    private val blurEdge = 76f
    private val blurScale = minOf(1f, blurEdge / max(bitmap.width, bitmap.height))
    private val blurred = bitmap.scale(
        max(1, (bitmap.width * blurScale).roundToInt()),
        max(1, (bitmap.height * blurScale).roundToInt()),
    ).scale(
        max(1, bitmap.width / 3),
        max(1, bitmap.height / 3),
    ).asImageBitmap()

    fun DrawScope.paint(offset: IntOffset = IntOffset.Zero, frosted: Boolean = false) {
        if (window.width <= 0 || window.height <= 0) return
        val scale = max(window.width.toFloat() / original.width, window.height.toFloat() / original.height)
        val width = (original.width * scale).roundToInt()
        val height = (original.height * scale).roundToInt()
        val top = if (alignTop) 0 else (window.height - height) / 2
        val image: ImageBitmap = if (frosted) blurred else original
        drawImage(
            image,
            dstOffset = IntOffset((window.width - width) / 2 - offset.x, top - offset.y),
            dstSize = IntSize(width, height),
            filterQuality = FilterQuality.Medium,
        )
    }
}
