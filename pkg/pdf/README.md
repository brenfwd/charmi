# pdf

A streaming PDF 1.7 writer, PDF/A-2b by default (`Info.pdfa`): pages in any size, JPEG / Flate / CCITT G4
images, an invisible OCR text layer (Helvetica with `/FontDescriptor` and `/Widths` for WinAnsi, plus
Type0/Identity-H with `ToUnicode` for any Unicode text), and Info + XMP metadata with an sRGB output intent.
Add it with `charmi add pdf` (`pdf = "toolchain"`).  The guide is [docs/pdf.md](docs/pdf.md).

| Module | What it has |
|---|---|
| `pdf` | `write`, `write_with`, `to_bytes`, `to_bytes_with`, `Document` (`start`, `page`, `scan_page`, `scan_jpeg`, `page_count`, `finish`, `deinit`), `Page` (`jpeg`, `jpeg_fit`, `gray`, `rgb`, `bilevel`, `text_layer`, `text_block`, `size`, `rect`), `Size` (`A4`, `A5`, `LETTER`, `LEGAL`), `Rect` (`fit`, `inset`), `PixelBox`, `ImageBox`, `Word`, `Scan`, `Info`, `PdfError`, `cm`, `mm`, `inch` |
| `pdf.g4` | `encode`: a CCITT Group 4 (T.6) encoder for packed 1-bit rows (`1 = black`, PDF `/BlackIs1 false`) |
| `pdf.jpeg` | `jpeg_info`: an 8-bit baseline/progressive DCT JPEG's size, components and Adobe APP14 `color_transform` |
| `pdf.text` | PDF numbers and strings, UTF-8 to WinAnsi, full standard-14 Helvetica widths, WinAnsi & Type0 ToUnicode CMaps |

Writing only: reading and parsing PDFs is a later slice.

## Example: a searchable scan

```charmi
import pdf
import pdf.Scan
import pdf.Word
import std.collections.List
import std.mem.Allocator

/// Builds one A4 PDF page in memory: the JPEG photo fitted inside 1 cm margins, with OCR words on top.
fn scan_to_pdf(alloc: Allocator, photo: []u8, words: []Word) pdf.PdfError!List(u8) {
    pdf.to_bytes(alloc, fn |photo, words| (doc) {
        doc.scan_page(pdf.A4, Scan { jpeg: photo, words: words, margin: pdf.cm(1.0) })
    })
}
```

## Third-party data

`src/srgb.icc` is `sRGB-v2-micro.icc` from [Compact-ICC-Profiles](https://github.com/saucecontrol/Compact-ICC-Profiles)
by Clinton Ingram, dedicated to the public domain under CC0-1.0 and pinned in `third_party/deps.toml`
(`[compact-icc-profiles]`).
