package local.aichatbot.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInWindow
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import kotlin.math.roundToInt

enum class BubbleStyle(val label: String) {
    Default("默认"), Cloud("白云"), Dog("小狗"), Cat("小猫"),
}

@Composable
internal fun ChatBubble(
    style: BubbleStyle,
    mine: Boolean,
    transparency: Int,
    wallpaper: ChatWallpaper? = null,
    gesture: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val alpha = 1f - transparency / 100f
    var position by remember { mutableStateOf<IntOffset?>(null) }
    val trackWallpaper = if (wallpaper == null) Modifier else Modifier.onGloballyPositioned {
        val origin = it.positionInWindow()
        position = if (origin.x.isFinite() && origin.y.isFinite())
            IntOffset(origin.x.roundToInt(), origin.y.roundToInt()) else null
    }
    if (style == BubbleStyle.Default) {
        val tint = (if (mine) Color(0xfff4dfe3) else Color.White).copy(alpha = alpha)
        val shape = RoundedCornerShape(if (mine) 15.dp else 4.dp, if (mine) 4.dp else 15.dp, 15.dp, 15.dp)
        Surface(shape = shape, color = if (wallpaper == null) tint else Color.Transparent,
            border = if (mine) null else BorderStroke(1.dp, Color(0xffecdcd9).copy(alpha = .68f))) {
            val layer = if (wallpaper == null) Modifier else trackWallpaper.drawBehind {
                if (transparency > 0) position?.let { with(wallpaper) { paint(it, frosted = true) } }
                drawRect(tint)
            }
            Column(layer.then(gesture).padding(horizontal = 11.dp, vertical = 7.dp)) { content() }
        }
        return
    }

    val (edge, incoming, outgoing) = when (style) {
        BubbleStyle.Cloud -> Triple(Color(0xff6084ad), Color(0xfff8fdff), Color(0xffdeeefe))
        BubbleStyle.Dog -> Triple(Color(0xff905534), Color(0xfffff9eb), Color(0xffffe2bf))
        BubbleStyle.Cat -> Triple(Color(0xff995275), Color(0xfffff6fc), Color(0xfffbddef))
        BubbleStyle.Default -> error("Default bubble is drawn by Surface")
    }
    Box(trackWallpaper.then(gesture).defaultMinSize(minWidth = 89.dp).drawBehind {
        val inset = 4.dp.toPx()
        val top = 12.dp.toPx()
        val bottom = size.height - 7.dp.toPx()
        val right = size.width - inset
        val radius = if (style == BubbleStyle.Cloud) 10.dp.toPx() else 6.dp.toPx()
        fun x(value: Float) = if (mine) size.width - value else value
        val outline = Path().apply {
            moveTo(x(inset + radius), top)
            lineTo(x(right - radius), top)
            quadraticTo(x(right), top, x(right), top + radius)
            lineTo(x(right), bottom - radius)
            quadraticTo(x(right), bottom, x(right - radius), bottom)
            lineTo(x(inset + radius), bottom)
            quadraticTo(x(inset), bottom, x(inset), bottom - radius)
            quadraticTo(x(inset), bottom - 4.dp.toPx(), x(1.dp.toPx()), bottom - 4.dp.toPx())
            quadraticTo(x(inset - 1.dp.toPx()), bottom - 11.dp.toPx(), x(inset), bottom - 12.dp.toPx())
            lineTo(x(inset), top + radius)
            quadraticTo(x(inset), top, x(inset + radius), top)
            close()
        }
        clipPath(outline) {
            if (wallpaper != null && transparency > 0) position?.let { with(wallpaper) { paint(it, frosted = true) } }
            drawRect((if (mine) outgoing else incoming).copy(alpha = alpha))
        }
        drawPath(outline, edge, style = Stroke(1.25.dp.toPx()))
    }) {
        Column(Modifier.padding(start = 16.dp, top = 23.dp, end = 16.dp, bottom = 15.dp)) { content() }
        when (style) {
            BubbleStyle.Cloud -> {
                Sticker(R.drawable.bubble_cloud_main, 34, mine, near = true, top = true)
                Sticker(R.drawable.bubble_cloud_top, 12, mine, near = false, top = true, offset = 8)
                Sticker(R.drawable.bubble_cloud_bottom, 22, mine, near = false, top = false)
                Sticker(R.drawable.bubble_cloud_spark, 10, mine, near = true, top = false, inset = 10)
            }
            BubbleStyle.Dog -> {
                Sticker(R.drawable.bubble_dog_main, 34, mine, near = true, top = true)
                Sticker(R.drawable.bubble_dog_top, 12, mine, near = false, top = true, offset = 8)
                Sticker(R.drawable.bubble_dog_bottom, 20, mine, near = false, top = false)
            }
            BubbleStyle.Cat -> {
                Sticker(R.drawable.bubble_cat_main, 35, mine, near = true, top = true)
                Sticker(R.drawable.bubble_cat_top, 12, mine, near = false, top = true, offset = 8)
                Sticker(R.drawable.bubble_cat_bottom, 18, mine, near = false, top = false)
            }
            BubbleStyle.Default -> Unit
        }
    }
}

@Composable
private fun BoxScope.Sticker(
    resource: Int,
    width: Int,
    mine: Boolean,
    near: Boolean,
    top: Boolean,
    offset: Int = 0,
    inset: Int = 0,
) {
    val left = near != mine
    val alignment = when {
        top && left -> Alignment.TopStart
        top -> Alignment.TopEnd
        left -> Alignment.BottomStart
        else -> Alignment.BottomEnd
    }
    val painter = painterResource(resource)
    Image(painter, contentDescription = null, modifier = Modifier.align(alignment)
        .padding(start = if (left) inset.dp else 0.dp, end = if (left) 0.dp else inset.dp, top = offset.dp)
        .width(width.dp).aspectRatio(painter.intrinsicSize.width / painter.intrinsicSize.height)
        .graphicsLayer { scaleX = if (mine) -1f else 1f })
}
