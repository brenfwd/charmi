# Writing PDFs with `pdf`

`pdf.Document` writes a PDF 1.7 file to any `io.Writer` as you build it.  Each object goes out as soon as it is
complete, so memory stays small however many pages there are: what is kept is one byte offset per object, the
open page's content stream (a few hundred bytes per text line) and a compressor's window while an image is being
compressed.

```charmi
var doc = pdf.Document.start(alloc, &mut file, pdf.Info { title: "Receipt", author: "Ada", created: Some(now) })?
errdefer doc.deinit()             // a failure part way releases the memory; the file is incomplete
doc.page(pdf.A4)?                 // opens page 1
doc.jpeg(photo, pdf.A4.rect())?   // ... draw on it
doc.page(pdf.LETTER.landscape())? // closes page 1, opens page 2
doc.text_block("Notes\nSecond line", pdf.LETTER.landscape().rect())?
doc.finish()?                     // closes the last page; page tree, catalog, xref, trailer
```

`Document` is linear: it ends in `finish` (which also releases it, even when writing fails) or `deinit`.

## Coordinates

Pages and drawing rectangles are in points (1/72 inch) with the origin at the bottom-left corner, PDF's own
convention.  `pdf.A4`, `pdf.A5`, `pdf.LETTER` and `pdf.LEGAL` are `Size`s; `size.landscape()` turns one,
`size.rect()` is the whole page, `rect.inset(margin)` shrinks a rectangle and `rect.fit(w, h)` is the largest
rectangle of proportions `w : h` centred inside it: where an image goes without distortion.

## Images

| Method | Pixels | Stored as |
|---|---|---|
| `jpeg(bytes, at)` | a JPEG file (gray, YCbCr or CMYK) | the bytes unchanged, `/DCTDecode`; size and components come from the frame header (`pdf.jpeg.jpeg_info`) |
| `gray(pixels, w, h, at)` | `w * h` bytes, rows top to bottom | `/FlateDecode`, compressed 64 KiB at a time |
| `rgb(pixels, w, h, at)` | `w * h * 3` bytes | `/FlateDecode` |
| `bilevel(bits, w, h, at)` | `h` rows of `(w + 7) / 8` bytes, MSB first, 1 = black | CCITT Group 4 (`/CCITTFaxDecode /K -1`), the smallest form of a scanned text page |

The image fills the rectangle `at` (it is stretched if the proportions differ; use `fit`).  `pdf.g4.encode` is the
G4 encoder on its own, writing to any `io.Writer`.  JBIG2 is not written yet.

## The OCR text layer

`text_layer(words, source, at)` puts each `Word` (its UTF-8 text and its box in the source image, top-left
origin, as OCR engines report it) on the page as invisible text (render mode 3), mapping the source image's
`source` size onto the rectangle `at` it was drawn into.  Each word is stretched (`Tz`) to its box's width and
sized to its height, and followed by a space, so viewers highlight the word where it is in the image and copy
whole lines with spaces between words.

When there are no word boxes, `text_block(text, at)` spreads the text over `at`, one line per text line, each
stretched to the rectangle's width: the page becomes searchable even if highlights are approximate.

The font is the standard Helvetica (not embedded) with WinAnsi encoding, which covers Latin-1, the euro sign and
typographic quotes and dashes; other characters are written as `?`.  A ToUnicode CMap is attached, so search and
copy give Unicode text in every viewer.

## Metadata and PDF/A

`Info` holds `title`, `author`, `subject`, `creator` (your application) and `created` (Unix seconds, UTC).  They
are written twice, as the Info dictionary and as an XMP packet that also declares PDF/A-2b
(`pdfaid:part 2, conformance B`).  The catalog carries an sRGB output intent (a 456-byte ICC profile, CC0).
With `created: None` no dates are written and the same input always gives the same bytes; the trailer's `/ID` is
a SHA-256 digest of the metadata and the object offsets.

What the writer does for PDF/A-2b: the binary header comment, XMP metadata matching the Info dictionary, the
output intent, a file identifier, no encryption, device color spaces covered by the output intent, `endstream`
on its own line.  The Helvetica font is not embedded, which PDF/A allows only for text that is not drawn (render
mode 3): any visible text would need an embedded font, which this writer does not draw.  Run a validator such as
veraPDF when conformance must be certified.

## Errors

`PdfError`: `Io` (the writer failed), `OutOfMemory`, `BadJpeg` (no readable frame header), `BadImage` (the
pixel buffer does not match the size given), `NoPage` (drawing before the first `page`).

## Not here yet

- Reading and parsing PDFs (a later slice).
- JBIG2 images, embedded fonts and visible text, vector drawing, annotations and links, encryption.
