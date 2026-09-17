# DIVA Project Vision

## 1. Product Idea

DIVA is a Telegram bot for working with files directly inside chat.

The name DIVA is also the product scope:

- **D** — Documents
- **I** — Images
- **V** — Videos
- **A** — Audios

The current bot already covers the `V` and `A` parts: users send a link, choose video or audio, and receive a file in Telegram.

The next strategic direction is the `D` part: documents. The bot should become a practical document assistant that can download, save, convert, compress, split, sign, and lightly edit documents without forcing users to install desktop software.

The core user promise:

```text
Send a document, document link, image, video, or audio.
DIVA understands the file type and offers useful actions.
The result comes back into the same Telegram chat.
```

This document focuses on the **Documents** module.

## 2. Why Documents Matter

People often need simple document operations on mobile:

- download a PDF from a link;
- turn PDF pages into images;
- combine photos into one PDF;
- compress a large PDF before sending it;
- split a PDF into separate files;
- remove unnecessary pages;
- add a signature or stamp;
- extract text from a PDF;
- convert DOCX to PDF;
- rename and save a document.

Most of these tasks are small, but traditional tools make them feel heavy:

```text
open website
upload file
watch ads
download result
move file back to Telegram
repeat
```

DIVA can turn this into a chat workflow:

```text
send file or link
tap action
receive finished file
```

## 3. Product Principles

### 3.1 Chat First

Telegram is the interface. The bot should avoid complicated forms and long instructions.

Good flow:

```text
User sends document
Bot detects PDF
Bot shows PDF actions
User taps "Compress"
Bot returns compressed PDF
```

Bad flow:

```text
Bot asks the user to understand codecs, page objects, rendering engines, DPI, or OCR internals.
```

### 3.2 Clear Actions Instead Of Technical Terms

Use labels that normal users understand:

- Save
- Convert
- Compress
- Split
- Sign
- Extract text
- PDF to images
- Images to PDF

Avoid exposing implementation words unless required:

- Ghostscript
- Poppler
- OCR engine
- PDF object stream
- rasterization

### 3.3 Safe Defaults

When a user does not know what to choose, DIVA should pick a good default:

- PDF image export: PNG or JPG at readable quality.
- PDF compression: balanced quality.
- PDF signing: bottom right on the last page.
- DOCX conversion: PDF.
- Image to PDF: one image per page.

Advanced options can come later.

### 3.4 Honest Limits

Some document operations are reliable, others are not.

DIVA should be clear when a task is difficult:

- editing existing PDF text may break layout;
- scanned PDFs need OCR;
- real digital signatures require certificates and key security;
- DOCX/PPTX/XLSX conversion needs LibreOffice on the server;
- password-protected PDFs may not be editable.

### 3.5 Keep Files Private

Documents can contain personal data. The bot must treat them more carefully than public video links.

Important rules:

- never commit user files to Git;
- store temporary files outside the repository or in ignored folders;
- automatically delete old working files;
- avoid logging document contents;
- avoid printing full private URLs when not needed;
- keep Telegram token, API hash, and other secrets in `.env` only.

## 4. Main User Inputs

DIVA should support three ways to start a document workflow.

### 4.1 User Sends A Document File

Example:

```text
User uploads contract.pdf
Bot: I found a PDF. What do you want to do?
```

This is the most reliable input type because Telegram already stores the file and provides metadata.

### 4.2 User Sends A Document Link

Example:

```text
User sends https://example.com/report.pdf
Bot downloads the file
Bot detects it as PDF
Bot shows document actions
```

This is useful for public links, cloud links, and direct PDF links.

Limits:

- some websites require login;
- Google Drive and similar links may need special handling;
- the server must check file size before downloading too much.

### 4.3 User Sends Images

Example:

```text
User uploads 5 photos of paper pages
Bot: Create PDF from these images?
```

This connects `D` and `I` in DIVA.

Possible actions:

- images to PDF;
- image compression;
- image format conversion;
- OCR text extraction;
- cleanup scans later.

## 5. Document Type Detection

DIVA should detect file type using a layered approach:

1. Telegram metadata when a user uploads a file.
2. File extension from filename or URL.
3. HTTP `Content-Type` header for links.
4. Magic bytes from the actual downloaded file.

Supported first document types:

- PDF: `.pdf`
- Word: `.docx`
- Text: `.txt`
- Images: `.jpg`, `.jpeg`, `.png`, `.webp`

Later:

- PowerPoint: `.pptx`
- Excel: `.xlsx`
- OpenDocument: `.odt`, `.ods`, `.odp`
- Archives: `.zip`, `.rar`, `.7z`

## 6. Document Action Menu

After detecting a document, the bot should show a type-specific menu.

For PDF:

```text
📄 PDF found: contract.pdf
What do you want to do?

💾 Save
🔄 Convert
🗜️ Compress
✂️ Split
🧹 Remove pages
🖼️ PDF to images
📝 Extract text
✍️ Sign
```

For DOCX:

```text
📄 DOCX found: agreement.docx
What do you want to do?

💾 Save
🔄 Convert to PDF
📝 Extract text
```

For images:

```text
🖼️ Image found
What do you want to do?

💾 Save
📄 Image to PDF
🔄 Convert format
🗜️ Compress image
📝 Extract text
```

## 7. Feature Groups

### 7.1 Save

Save means:

- download the original file;
- validate size;
- send it back into Telegram chat;
- optionally keep a temporary direct-download fallback link if Telegram refuses the file.

This is the simplest document workflow and should be implemented first.

Use cases:

- user has a direct PDF link and wants it as a Telegram file;
- user wants to archive a web document into chat;
- user wants to forward the document to another chat.

Implementation difficulty: **easy**.

### 7.2 Convert

Conversion turns one format into another.

First useful conversions:

- PDF to PNG/JPG pages;
- PNG/JPG/WebP to PDF;
- DOCX to PDF;
- DOCX to TXT;
- TXT to PDF;
- PDF to TXT when text layer exists.

Later conversions:

- PPTX to PDF;
- XLSX to PDF;
- HTML to PDF;
- PDF to DOCX;
- scanned PDF to searchable PDF with OCR.

Implementation difficulty:

- PDF to images: **easy to medium**.
- Images to PDF: **easy**.
- DOCX to PDF: **medium**, needs LibreOffice headless on the server.
- PDF to DOCX: **hard**, output quality is often imperfect.

Recommended MVP:

1. PDF to images.
2. Images to PDF.
3. DOCX to PDF after LibreOffice is installed and tested.

### 7.3 Compress

Compression reduces file size.

PDF compression can include:

- compress embedded images;
- downscale large images;
- remove unused metadata;
- rewrite PDF structure;
- keep readable quality.

User options:

```text
🗜️ Compress PDF

Balanced
Small file
Best quality
```

Implementation difficulty: **medium**.

Recommended tools:

- Ghostscript for PDF compression;
- pypdf for simple rewriting and metadata cleanup;
- Pillow for image compression.

Risks:

- too much compression can make scans unreadable;
- some PDFs do not compress much;
- password-protected PDFs may fail.

### 7.4 Split And Page Management

PDF page operations:

- split every page into a separate PDF;
- extract selected pages;
- remove selected pages;
- reorder pages;
- rotate pages.

Example user flow:

```text
User sends PDF
Bot: What pages do you need?
User sends: 1-3, 7, 10
Bot returns a new PDF with those pages
```

Implementation difficulty: **easy to medium**.

Recommended tool:

- pypdf.

Important validation:

- page numbers must exist;
- ranges must be correct;
- output file should not be empty.

### 7.5 PDF To Images

Convert each PDF page to an image.

User options:

```text
🖼️ PDF to images

PNG
JPG
First page only
All pages
```

Implementation difficulty: **easy to medium**.

Recommended tools:

- Poppler (`pdftoppm`);
- Python wrapper if useful.

Output strategy:

- one image for a single-page PDF;
- ZIP archive for many pages;
- or send first N images and package the rest.

MVP default:

- convert all pages to JPG;
- if many pages, return a ZIP.

### 7.6 Extract Text

Two levels exist.

Level 1: extract embedded text from real text PDFs.

Examples:

- invoices generated by software;
- contracts exported from Word;
- reports created digitally.

Implementation difficulty: **easy**.

Recommended tools:

- pypdf;
- pdfplumber.

Level 2: OCR for scanned PDFs and photographed documents.

Examples:

- scanned passport copy;
- photo of paper form;
- scanned contract.

Implementation difficulty: **medium to hard**.

Recommended tools:

- Tesseract OCR;
- OCRmyPDF for searchable PDFs.

Recommended MVP:

- start with embedded text extraction only;
- later add OCR as a separate feature.

### 7.7 Sign PDF

There are two different meanings of signing.

#### Visual Signature

The user provides a signature image, and DIVA places it on the PDF.

Flow:

```text
User sends PDF
User taps "Sign"
Bot asks for signature image
Bot asks page: first, last, all, page number
Bot asks position: bottom left, bottom center, bottom right
Bot returns signed PDF
```

Implementation difficulty: **medium**.

Recommended MVP:

- support PNG/JPG signature image;
- place it on the last page;
- offer three positions;
- keep original PDF pages otherwise unchanged.

#### Digital Signature

This is a cryptographic/legal signature with a certificate.

Implementation difficulty: **hard**.

Reasons:

- certificates and private keys must be stored securely;
- user password or hardware token may be required;
- laws differ by country;
- bad implementation can create false trust.

Recommendation:

- do not implement real digital signatures in MVP;
- document it as a future enterprise feature.

### 7.8 Light PDF Editing

Safe editing actions:

- add text label;
- add date;
- add page numbers;
- add watermark;
- add image or logo;
- cover an area with a white rectangle;
- highlight area;
- stamp approved/rejected.

Risky editing actions:

- replace existing PDF text;
- reflow paragraphs;
- edit complex tables;
- preserve exact fonts and layout.

Important product rule:

```text
DIVA should not promise full Acrobat-level PDF editing in MVP.
```

Instead, MVP can support practical overlays:

- "add this text to page 1";
- "put a signature bottom right";
- "add watermark to all pages".

Implementation difficulty:

- overlays: **medium**;
- true text replacement: **hard**.

## 8. Suggested Document MVP

The first document MVP should be useful but technically stable.

Recommended scope:

1. Accept PDF/document file uploads in Telegram.
2. Accept direct document URLs.
3. Detect PDF, DOCX, TXT, JPG, PNG, WEBP.
4. Save original file back into Telegram.
5. PDF info:
   - filename;
   - size;
   - page count.
6. PDF to images.
7. Images to PDF.
8. Extract text from text-based PDF.
9. Split or extract PDF pages.
10. Visual PDF signature with uploaded image.

Features to delay:

- real digital signatures;
- OCR;
- PDF text replacement;
- PDF to DOCX;
- arbitrary document editing;
- cloud storage integration;
- account system.

## 9. User Experience Flows

### 9.1 PDF Save Flow

```text
User: sends PDF link
Bot: Downloads and detects PDF
Bot: Shows actions
User: taps Save
Bot: Sends PDF file into chat
Bot: Shows "Send another link" action
```

### 9.2 PDF To Images Flow

```text
User: uploads document.pdf
Bot: PDF found, 8 pages
User: taps PDF to images
Bot: asks PNG or JPG
User: taps JPG
Bot: renders pages
Bot: sends ZIP with 8 images
```

### 9.3 Image To PDF Flow

```text
User: uploads photos
Bot: I received 4 images
User: taps Create PDF
Bot: creates one PDF with 4 pages
Bot: sends result.pdf
```

### 9.4 PDF Signature Flow

```text
User: uploads contract.pdf
Bot: PDF found
User: taps Sign
Bot: Send signature image
User: sends signature.png
Bot: Where to place it?
User: taps Bottom right, last page
Bot: returns signed_contract.pdf
```

### 9.5 Extract Text Flow

```text
User: uploads report.pdf
Bot: PDF found
User: taps Extract text
Bot: extracts embedded text
Bot: sends report.txt
```

If no text layer exists:

```text
Bot: I cannot find selectable text in this PDF. OCR will be added later.
```

## 10. Architecture Direction

The document module should not be placed directly into `app/bot.py`.

Recommended structure:

```text
app/
├── bot.py                  Telegram handlers and routing
├── delivery.py             Sending files and fallback links
├── downloader.py           Current media downloader
├── documents.py            Document service facade
├── document_types.py       Type detection and metadata
├── pdf_tools.py            PDF operations
├── image_tools.py          Image operations
└── jobs.py                 Job state
```

### 10.1 Document Service

`documents.py` should provide high-level methods:

```text
analyze_document(path) -> DocumentInfo
download_document_url(url) -> DocumentFile
convert_pdf_to_images(path, output_format) -> DocumentResult
create_pdf_from_images(paths) -> DocumentResult
extract_pdf_text(path) -> DocumentResult
split_pdf(path, pages) -> DocumentResult
sign_pdf(path, signature_image, page, position) -> DocumentResult
```

Telegram handlers should call these methods instead of manipulating PDF internals directly.

### 10.2 Job Model

Document jobs should reuse the existing job/progress system.

Possible stages:

- downloading;
- analyzing;
- converting;
- compressing;
- signing;
- uploading;
- done;
- failed.

### 10.3 Storage

Each document operation should use a per-job working directory:

```text
downloads/
└── user-id-job-id/
    ├── input.pdf
    ├── signature.png
    └── output.pdf
```

Old files should be cleaned automatically.

### 10.4 Delivery

Use the existing `DeliveryService`.

Rules:

- send normal files directly to Telegram;
- use local Telegram Bot API for files over 49 MB;
- keep direct link fallback when Telegram refuses;
- send many images as ZIP instead of flooding chat.

## 11. Technical Dependencies

Likely dependencies for document MVP:

- `pypdf` for PDF page operations;
- `Pillow` for image handling;
- `pdfplumber` for text extraction;
- Poppler command-line tools for PDF rendering;
- Ghostscript for PDF compression;
- LibreOffice headless for DOCX/PPTX/XLSX conversion later;
- Tesseract or OCRmyPDF for OCR later.

Important server packages:

```text
poppler-utils
ghostscript
libreoffice
tesseract-ocr
```

Not all packages are needed on day one. The first document MVP can start with `pypdf` and `Pillow`, then add Poppler and LibreOffice when those features are implemented.

## 12. Security And Privacy

Document features increase privacy risk.

Minimum rules:

- do not store files forever;
- auto-delete job folders after a configured time;
- do not log document text;
- do not log private links with tokens if avoidable;
- sanitize filenames;
- enforce max file size before processing;
- block dangerous file extensions from being executed;
- treat archives carefully to avoid zip bombs;
- avoid shell injection by passing command arguments as lists, not strings.

For signing:

- visual signature images are temporary files;
- never store signatures permanently unless the user explicitly asks later;
- real digital signatures require a separate security design.

## 13. Error Handling

The bot should explain document errors in simple language.

Examples:

```text
This PDF is password-protected. I cannot process it yet.
```

```text
The file is too large for this operation.
```

```text
I could not extract text. This may be a scanned PDF. OCR is not enabled yet.
```

```text
DOCX to PDF conversion is temporarily unavailable on the server.
```

Errors should not expose stack traces to users.

## 14. Testing Strategy

Every document operation should have tests.

Unit tests:

- file type detection;
- page range parsing;
- output filename generation;
- size validation;
- unsupported type handling.

Integration tests:

- PDF split;
- PDF merge;
- PDF to image with sample PDF;
- image to PDF;
- text extraction from sample text PDF;
- signature overlay.

Bot tests:

- PDF upload shows PDF menu;
- clicking action calls correct service;
- large output uses delivery fallback;
- cancel clears pending document state.

Test files should be small and safe to commit.

## 15. Complexity Map

| Feature | User Value | Complexity | MVP Candidate |
| --- | --- | --- | --- |
| Save document from link | High | Easy | Yes |
| Detect PDF/DOCX/images | High | Easy | Yes |
| PDF page count/info | Medium | Easy | Yes |
| Images to PDF | High | Easy | Yes |
| Split/extract PDF pages | High | Easy/Medium | Yes |
| PDF to images | High | Medium | Yes |
| Extract embedded PDF text | Medium | Easy/Medium | Yes |
| Visual PDF signature | High | Medium | Yes |
| PDF compression | High | Medium | Maybe |
| DOCX to PDF | High | Medium | Maybe |
| OCR | High | Medium/Hard | Later |
| PDF text replacement | Medium | Hard | Later |
| Real digital signature | Medium/High | Hard | Later |
| Cloud drive integrations | Medium | Medium/Hard | Later |

## 16. Recommended First Implementation Order

1. Add document intake:
   - Telegram document upload;
   - direct document URL download;
   - file type detection.
2. Add PDF action menu.
3. Add "Save" action.
4. Add PDF metadata:
   - file size;
   - page count.
5. Add page range parser.
6. Add split/extract PDF pages.
7. Add images to PDF.
8. Add PDF to images.
9. Add embedded text extraction.
10. Add visual signature.
11. Add compression.
12. Add DOCX to PDF.

This order keeps the MVP stable. Each step can be tested and shipped independently.

## 17. Open Product Questions

These questions should be answered before building the full document module:

- Should DIVA accept files only in private chats, or also in groups?
- Should the bot keep user documents for any time after delivery?
- Should users be able to combine multiple files across messages?
- Should visual signatures be saved for reuse, or always temporary?
- What maximum document size should be allowed per operation?
- Should generated ZIP files be used for multi-page image exports?
- Should OCR support Russian and English first?
- Should document actions have a `/documents` mode, or should DIVA auto-detect everything?

Recommended default answers for MVP:

- support private chats first;
- do not store documents after cleanup time;
- allow multi-image collection for images-to-PDF;
- keep signatures temporary;
- use existing max file limits;
- use ZIP for many generated images;
- delay OCR;
- auto-detect input type.

## 18. Definition Of Done For Document MVP

The document MVP is done when:

- a user can upload a PDF and see document actions;
- a user can send a direct PDF link and receive the downloaded file;
- a user can get PDF page count and size;
- a user can extract selected pages from PDF;
- a user can convert images into a PDF;
- a user can convert PDF pages into images or ZIP;
- a user can extract text from a text-based PDF;
- a user can visually sign a PDF with an uploaded image;
- all important document logic has tests;
- the server deploy is documented and verified;
- old temporary document files are cleaned automatically.

## 19. Near-Term MVP Proposal

The safest first slice is:

```text
Document intake + PDF detection + Save + PDF info + split/extract pages
```

Why this slice:

- it creates the foundation for all future document actions;
- it does not require heavy system packages;
- it can be implemented with small Python dependencies;
- it is easy to test;
- it gives immediate value to users.

After that, add:

```text
Images to PDF + PDF to images + visual signature
```

That would make the `D` part of DIVA feel real and useful without overloading the first implementation.
