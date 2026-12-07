# Writing PDFs with `pdf`

`pdf` writes a PDF 1.7 file to any `io.Writer` (`pdf.write`, `pdf.write_with`) or into a `List(u8)`
(`pdf.to_bytes`, `pdf.to_bytes_with`) as you build it.  Each page and image goes out as soon as it is
complete, so memory stays small however many pages there are: what is kept is one byte offset per object,
the open page's content stream, the distinct non-WinAnsi Unicode scalars seen in OCR text, and a compressor's
window while an image is being compressed.

```charmi
let bytes = pdf.to_bytes_with(
    alloc,
    pdf.Info { title: "Receipt", author: "Ada", created: Some(now) },
    fn |photo, words| (doc) {
        doc.scan_page(pdf.A4, pdf.Scan { jpeg: photo, words: words, margin: pdf.cm(1.0) })?
        doc.page(pdf.LETTER.landscape(), fn (p) {
            p.text_block("Notes\nSecond line", p.rect().inset(pdf.inch(0.5)))
        })
    },
)?
```

For manual streaming across event loops, `Document.start(alloc, out, info)` (where `info` defaults to
`Info {}`) returns a linear `Document` ended with `finish()` or `deinit()`.

## Coordinates and units

Page coordinates (`Rect`) are in PDF points (`1/72 inch`) with the origin at the bottom-left corner.
`pdf.cm(x)`, `pdf.mm(x)` and `pdf.inch(x)` convert to points.  `pdf.A4`, `pdf.A5`, `pdf.LETTER` and
`pdf.LEGAL` are `Size`s; `size.landscape()` turns one, `size.rect()` is the whole page, `rect.inset(margin)`
shrinks a rectangle (clamping to non-negative dimensions) and `rect.fit(w, h)` is the largest rectangle of
proportions `w : h` centred inside it.

Source-image OCR coordinates use a distinct `PixelBox` (top-left origin in source pixels), eliminating
coordinate-origin mixups at compile time.  `Page`'s image methods return an `ImageBox` combining the placed
`rect` and the source `source` size, which `Page.text_layer` takes directly.

## Images

| Method on `Page` | Pixels | Stored as |
|---|---|---|
| `jpeg(bytes, at)` / `jpeg_fit(bytes, margin)` | an 8-bit baseline/progressive DCT JPEG (gray, YCbCr/RGB, or CMYK when `pdfa: false`) | the bytes unchanged, `/DCTDecode`, with Adobe APP14 `ColorTransform` / `/Decode` handled |
| `gray(pixels, w, h, at)` | `w * h` bytes, rows top to bottom | `/FlateDecode`, compressed 64 KiB at a time |
| `rgb(pixels, w, h, at)` | `w * h * 3` bytes | `/FlateDecode` |
| `bilevel(bits, w, h, at)` | `h` rows of `(w + 7) / 8` bytes, MSB first, 1 = black | CCITT Group 4 (`/CCITTFaxDecode /K -1`, `/BlackIs1 false`) |

`Document.scan_page(size, Scan { jpeg, words, margin })` and `Document.scan_jpeg(size, jpeg, words, margin)`
open a page, fit the JPEG once inside `margin`, and add the OCR text layer when `words` is non-empty.
`pdf.g4.encode` is the G4 encoder on its own (`1 = black`, matching PDF's default `/BlackIs1 false`).

## The OCR text layer

`p.text_layer(words, at)` places each `Word` (`text` + `PixelBox`) on the page as invisible text (render mode
3), mapped from `at.source` onto `at.rect`.  Each word is stretched (`Tz`) strictly to its box without
trailing spaces inside `Tj`.  `p.text_block(text, at)` spreads lines over `at` capped at `12 pt`, keeping
`Tf` and `Tz` non-zero even on tiny boxes or long lines.

Words whose characters all fall in WinAnsi use `/F1` (standard-14 `/Helvetica` with `/FontDescriptor`,
`/FirstChar 32 /LastChar 255 /Widths` and a WinAnsi `ToUnicode` CMap).  Any word or line with non-WinAnsi
characters (Polish, Greek, CJK, `−`, emoji, ...) uses `/F2`, a `/Type0` `/Identity-H` font with `/CIDToGIDMap
/Identity` and a per-document `ToUnicode` CMap, so copy and search never lose characters to `?`.

## Metadata and PDF/A

`Info` holds `title`, `author`, `subject`, `creator`, `created` (Unix seconds UTC, or `None` for
deterministic output) and `pdfa: bool = true`.  With `pdfa: true`, the document emits PDF/A-2b XMP
identification, the CC0 sRGB output intent (`[compact-icc-profiles]` in `third_party/deps.toml`), and refuses
4-component CMYK JPEGs with `PdfError.CmykNotPdfA`.  Set `pdfa: false` to allow CMYK JPEGs without PDF/A
claims.  `Info` and XMP sanitize control characters and invalid UTF-8 identically so both always agree.

## Errors

`PdfError` implements `Format` (`{}`): `Io`, `OutOfMemory`, `BadJpeg`, `CmykNotPdfA`, `BadImage`,
`EmptyRect`, and `Aborted` (after a mid-stream I/O or allocation failure poisons the document).

## Not here yet

- Reading and parsing PDFs (a later slice).
- JBIG2 images, embedded visible fonts, vector drawing, annotations and links, encryption.
