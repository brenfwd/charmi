# pdf

A streaming PDF 1.7 writer, PDF/A-2b-friendly: pages in any size, JPEG / Flate / CCITT G4 images, an invisible
OCR text layer that makes scans searchable, and Info + XMP metadata with an sRGB output intent.  Add it with
`charmi add pdf` (`pdf = "toolchain"`).  The guide is [docs/pdf.md](docs/pdf.md).

| Module | What it has |
|---|---|
| `pdf` | `Document` (`start`, `page`, `jpeg`, `gray`, `rgb`, `bilevel`, `text_layer`, `text_block`, `finish`, `deinit`), `Size` and the page sizes `A4`, `A5`, `LETTER`, `LEGAL`, `Rect` (`fit`, `inset`), `Word`, `Info`, `PdfError` |
| `pdf.g4` | `encode`: a CCITT Group 4 (T.6) encoder for packed 1-bit rows |
| `pdf.jpeg` | `jpeg_info`: a JPEG's size, components and precision from its frame header |
| `pdf.text` | PDF numbers and strings, UTF-8 to WinAnsi, Helvetica widths, the WinAnsi ToUnicode CMap |

Writing only: reading and parsing PDFs is a later slice.

## Example: a searchable scan

```charmi
import pdf
import pdf.Document
import pdf.Rect
import pdf.Size
import pdf.Word
import std.io
import std.mem.Allocator

/// Writes one A4 page: the photo, fitted inside 1 cm margins, with its OCR words as invisible text on top.
fn scan_to_pdf(alloc: Allocator, out: dyn io.Writer, photo: []u8, photo_size: Size, words: []Word) pdf.PdfError!void {
    var doc = Document.start(alloc, out, pdf.Info { title: "Scan", creator: "my-app" })?
    errdefer doc.deinit()
    doc.page(pdf.A4)?
    let place = pdf.A4.rect().inset(28.35).fit(photo_size.w, photo_size.h)
    doc.jpeg(photo, place)?
    doc.text_layer(words, photo_size, place)?
    doc.finish()
}
```

## Third-party data

`src/srgb.icc` is `sRGB-v2-micro.icc` from [Compact-ICC-Profiles](https://github.com/saucecontrol/Compact-ICC-Profiles)
by Clinton Ingram, dedicated to the public domain under CC0-1.0: the output intent's ICC profile.
