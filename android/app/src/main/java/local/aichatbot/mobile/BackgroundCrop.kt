package local.aichatbot.mobile

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas as BitmapCanvas
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Rect
import android.content.ContentResolver
import android.media.ExifInterface
import android.net.Uri
import android.os.Build
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import java.io.IOException
import kotlin.math.max
import kotlin.math.roundToInt

internal data class BackgroundCrop(val x: Float = .5f, val y: Float = .5f, val zoom: Float = 1f) {
    fun adjusted(image: IntSize, frame: IntSize, anchor: Offset, pan: Offset, scale: Float): BackgroundCrop {
        val currentScale = coverScale(image, frame) * zoom
        val nextZoom = (zoom * scale).coerceIn(1f, 6f)
        val nextScale = coverScale(image, frame) * nextZoom
        val dx = anchor.x - frame.width / 2f
        val dy = anchor.y - frame.height / 2f
        val halfWidth = (frame.width / (2 * image.width * nextScale)).coerceAtMost(.5f)
        val halfHeight = (frame.height / (2 * image.height * nextScale)).coerceAtMost(.5f)
        return BackgroundCrop(
            (x + (dx / currentScale - (dx + pan.x) / nextScale) / image.width)
                .coerceIn(halfWidth, 1 - halfWidth),
            (y + (dy / currentScale - (dy + pan.y) / nextScale) / image.height)
                .coerceIn(halfHeight, 1 - halfHeight),
            nextZoom,
        )
    }

    fun source(image: IntSize, frame: IntSize): Rect {
        val scale = coverScale(image, frame) * zoom
        val width = (frame.width / scale).roundToInt().coerceIn(1, image.width)
        val height = (frame.height / scale).roundToInt().coerceIn(1, image.height)
        val left = (x * image.width - width / 2f).roundToInt().coerceIn(0, image.width - width)
        val top = (y * image.height - height / 2f).roundToInt().coerceIn(0, image.height - height)
        return Rect(left, top, left + width, top + height)
    }
}

private fun coverScale(image: IntSize, frame: IntSize): Float =
    max(frame.width.toFloat() / image.width, frame.height.toFloat() / image.height)

internal fun readBackgroundImage(resolver: ContentResolver, uri: Uri): Bitmap {
    if (Build.VERSION.SDK_INT >= 28) {
        return ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, uri)) { decoder, info, _ ->
            decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            val longest = max(info.size.width, info.size.height)
            if (longest > 3072) {
                val scale = 3072f / longest
                decoder.setTargetSize(
                    (info.size.width * scale).roundToInt().coerceAtLeast(1),
                    (info.size.height * scale).roundToInt().coerceAtLeast(1),
                )
            }
        }
    }
    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, options) }
    val longest = max(options.outWidth, options.outHeight)
    if (longest <= 0) throw IOException("Invalid image")
    options.inJustDecodeBounds = false
    options.inSampleSize = 1
    while (longest / options.inSampleSize > 3072) options.inSampleSize *= 2
    val bitmap = resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, options) }
        ?: throw IOException("Invalid image")
    val orientation = try {
        resolver.openInputStream(uri)?.use { ExifInterface(it).getAttributeInt(ExifInterface.TAG_ORIENTATION, 1) }
    } catch (_: IOException) {
        null
    }
    val transform = Matrix()
    when (orientation) {
        ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> transform.setScale(-1f, 1f)
        ExifInterface.ORIENTATION_ROTATE_180 -> transform.setRotate(180f)
        ExifInterface.ORIENTATION_FLIP_VERTICAL -> transform.setScale(1f, -1f)
        ExifInterface.ORIENTATION_TRANSPOSE -> { transform.setRotate(90f); transform.postScale(-1f, 1f) }
        ExifInterface.ORIENTATION_ROTATE_90 -> transform.setRotate(90f)
        ExifInterface.ORIENTATION_TRANSVERSE -> { transform.setRotate(-90f); transform.postScale(-1f, 1f) }
        ExifInterface.ORIENTATION_ROTATE_270 -> transform.setRotate(-90f)
    }
    return if (transform.isIdentity) bitmap
    else Bitmap.createBitmap(bitmap, 0, 0, bitmap.width, bitmap.height, transform, true)
}

internal fun cropBackground(image: Bitmap, frame: IntSize, crop: BackgroundCrop): Bitmap {
    val source = crop.source(IntSize(image.width, image.height), frame)
    val factor = minOf(1f, 1920f / max(frame.width, frame.height))
    val width = (frame.width * factor).roundToInt().coerceAtLeast(1)
    val height = (frame.height * factor).roundToInt().coerceAtLeast(1)
    val result = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
    val canvas = BitmapCanvas(result)
    canvas.drawColor(0xfffffaf7.toInt())
    canvas.drawBitmap(image, source, Rect(0, 0, width, height), Paint(Paint.FILTER_BITMAP_FLAG))
    return result
}

@Composable
internal fun BackgroundCropScreen(
    image: Bitmap,
    window: IntSize,
    saving: Boolean,
    error: String?,
    initial: BackgroundCrop = BackgroundCrop(),
    avatar: Boolean = false,
    cancel: () -> Unit,
    save: (IntSize, BackgroundCrop) -> Unit,
) {
    var x by rememberSaveable { mutableFloatStateOf(initial.x) }
    var y by rememberSaveable { mutableFloatStateOf(initial.y) }
    var zoom by rememberSaveable { mutableFloatStateOf(initial.zoom) }
    val imageSize = remember(image) { IntSize(image.width, image.height) }
    val bitmap = remember(image) { image.asImageBitmap() }
    val ratio = window.width.toFloat() / window.height
    Column(Modifier.fillMaxSize().safeDrawingPadding().padding(horizontal = 16.dp, vertical = 8.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = cancel, enabled = !saving) { Text("取消") }
            Text(if (avatar) "裁剪头像" else "裁剪背景", Modifier.weight(1f),
                style = MaterialTheme.typography.titleMedium, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            TextButton(onClick = { save(window, BackgroundCrop(x, y, zoom)) }, enabled = !saving) {
                Text(if (saving) "保存中…" else "使用")
            }
        }
        BoxWithConstraints(Modifier.fillMaxWidth().weight(1f), contentAlignment = Alignment.Center) {
            val width = minOf(maxWidth, maxHeight * ratio)
            if (width <= 0.dp) return@BoxWithConstraints
            val shape = if (avatar) CircleShape else RectangleShape
            Canvas(
                Modifier.width(width).aspectRatio(ratio).clip(shape)
                    .background(MaterialTheme.colorScheme.surfaceVariant)
                    .border(1.dp, MaterialTheme.colorScheme.outline, shape)
                    .pointerInput(imageSize, ratio, saving) {
                        detectTransformGestures { centroid, pan, gestureZoom, _ ->
                            if (!saving) {
                                val next = BackgroundCrop(x, y, zoom).adjusted(imageSize, size, centroid, pan, gestureZoom)
                                x = next.x
                                y = next.y
                                zoom = next.zoom
                            }
                        }
                    },
            ) {
                val frame = IntSize(size.width.roundToInt().coerceAtLeast(1), size.height.roundToInt().coerceAtLeast(1))
                val source = BackgroundCrop(x, y, zoom).source(imageSize, frame)
                drawImage(
                    bitmap, srcOffset = IntOffset(source.left, source.top),
                    srcSize = IntSize(source.width(), source.height()), dstSize = frame,
                    filterQuality = FilterQuality.Medium,
                )
                if (!avatar) {
                    val thirds = Color.White.copy(alpha = .38f)
                    for (part in 1..2) {
                        val across = size.width * part / 3
                        val down = size.height * part / 3
                        drawLine(thirds, Offset(across, 0f), Offset(across, size.height))
                        drawLine(thirds, Offset(0f, down), Offset(size.width, down))
                    }
                }
            }
        }
        Text(error ?: "拖动图片调整位置，双指缩放", Modifier.padding(top = 8.dp),
            color = if (error == null) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.error)
    }
}
