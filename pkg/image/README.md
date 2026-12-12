# image

Owned images and borrowed views of `u8` or `f32` samples (gray, RGB, RGBA), with the operations a scanning or
vision pipeline needs, and JPEG / PNG decoding.  Add it with `charmi add image` (`image = "toolchain"`).  JPEG goes
through the vendored libjpeg-turbo, so a project that sets `[audit] deny_unsafe = true` (the `charmi new` default)
lists the package: `allow_unsafe = ["image"]`.

| Module | What it has |
|---|---|
| `image.core` | `Image(T)` (owned), `View(T)` (borrowed rectangle: `crop`, `row`, `at`), `draw_rect` |
| `image.geometry` | `to_gray`, `to_rgb`, `to_float`, `to_bytes`; bilinear `sample` with `Edge` modes; `remap` (dense backward map), `remap_mesh` (coarse grid of source points); `Homography.from_points`, `warp_perspective`; `resize` (`Interp.Bilinear`, `Interp.Area`) |
| `image.filter` | separable `gaussian_blur`, `sobel`, `gradient_magnitude` |
| `image.binary` | `threshold_sauvola` (integral images), `otsu_level` / `threshold_otsu`, `invert`, `connected_components` (labels plus bbox, area and centroid per component) |
| `image.codec` | `decode` (sniffs JPEG / PNG, applies EXIF orientation), `decode_with` (`DecodeOptions`: `gray`, a minimum size `min_width` / `min_height` a JPEG is DCT-scaled down to while decoding, and `max_shrink` to limit the factor), `info` (format, upright and stored size, EXIF orientation from the header alone; `Info.fit_long_side`, `Info.scale_for`), `sniff` (`Format`), `exif_orientation`, `orient` |
| `image.jpeg`, `image.png` | `decode_jpeg`, `decode_jpeg_with`, `encode_jpeg(src, quality, Subsampling, &mut out)` (libjpeg-turbo, vendored and linked statically); `decode_png` (in Charmi, over std.compress) |

Conventions: pixel centres are at whole coordinates; sides are at most 65535 pixels; a mask is a gray `Image(u8)`
whose foreground is 255, and the thresholds mark the *dark* side (ink on paper) as foreground.  Most operations
are also methods of `View(T)`, so a pipeline reads left to right.

## Example: find the text blocks of a photographed page

```charmi
import image
import image.binary
import std.mem.Allocator

/// Draws a red box around every ink blob of a page photo that is bigger than a speck.
fn outline_blobs(alloc: Allocator, jpeg_bytes: []u8) !image.Image(u8) {
    var photo = image.decode(alloc, jpeg_bytes)?          // upright, whatever the phone's EXIF says
    errdefer photo.deinit()
    var gray = photo.view().to_gray(alloc)?
    defer gray.deinit()
    var ink = binary.threshold_sauvola(alloc, gray.view(), 25, 0.3)?   // robust to uneven lighting
    defer ink.deinit()
    var blobs = binary.connected_components(alloc, ink.view(), image.Connectivity.Eight)?
    defer blobs.deinit()
    for c in blobs.stats.iter() {
        if c.area >= 20 { photo.draw_rect(c.x, c.y, c.width, c.height, 2, &[255u8, 0, 0]) }
    }
    Ok(photo)
}
```

## Example: analyse a small decode, report in full-resolution pixels

`info` reads only the header, so the target size is known before any pixel is decoded, and `Scale` maps
results back from the decoded image (the JPEG is DCT-scaled in eighths, so the decoded size is not exactly the
target).

```charmi
import image
import std.mem.Allocator

/// The box `[x, y, width, height]` of the first ink blob of a photo, in full-resolution pixels, found on a
/// 1280-pixel decode.
fn first_blob(alloc: Allocator, bytes: []u8) ![4]u32 {
    let info = image.info(bytes)?                         // header only: upright size, orientation
    let options = info.fit_long_side(1280)                // decode at the smallest scale that keeps 1280 px
    let scale = info.scale_for(options)                   // what decode_with will actually use
    var small = image.decode_with(alloc, bytes, options)?
    defer small.deinit()
    var gray = small.view().to_gray(alloc)?
    defer gray.deinit()
    var ink = image.binary.threshold_sauvola(alloc, gray.view(), 25, 0.3)?
    defer ink.deinit()
    var blobs = image.binary.connected_components(alloc, ink.view(), image.Connectivity.Eight)?
    defer blobs.deinit()
    let c = blobs.stats.get(0) ?? return Err(image.ImageError.BadSize)
    // Map back: the box in the full-resolution upright image (`info.width` x `info.height`).
    Ok([scale.up(c.x as u32), scale.up(c.y as u32), scale.up(c.width as u32), scale.up(c.height as u32)])
}
```

For a PNG, or an image smaller than the target, `scale` is 8/8 and the decode is full size.

To straighten the page instead, map its four corners onto a rectangle and warp:

```charmi
let corners = [
    image.Point { x: 412.0, y: 230.0 },
    image.Point { x: 2890.0, y: 310.0 },
    image.Point { x: 2950.0, y: 3920.0 },
    image.Point { x: 350.0, y: 3880.0 },
]
let page = [
    image.Point { x: 0.0, y: 0.0 },
    image.Point { x: 1699.0, y: 0.0 },
    image.Point { x: 1699.0, y: 2199.0 },
    image.Point { x: 0.0, y: 2199.0 },
]
let h = image.Homography.from_points(corners, page) ?? return Err(image.ImageError.BadSize)
var flat = photo.view().warp_perspective(alloc, h, 1700, 2200, image.Edge.Clamp)?
defer flat.deinit()
```

Or crop without copying: `photo.crop(x, y, w, h)` is a `View(u8)`; `.to_image(alloc)` copies it.
