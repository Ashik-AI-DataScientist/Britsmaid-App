# Guest stay register and ID responsiveness

Admin property pages now offer Guest stay records. Choose stay dates, find overlapping confirmed bookings, open the existing review page or download one branded A4 PDF. The report includes stay details, named guest submissions, review status and retained ID images. Check-in not recorded, missing submissions, previous submissions and unavailable/expired IDs are labelled explicitly.

## Privacy and limits

Both new endpoints require admin authorization. Owners and staff cannot list or export IDs. Exports are audited separately and do not count as an ID review. Private storage, encryption, document deletion rules and the existing 90-day post-checkout retention remain unchanged. There are no migrations or existing-photo changes.

PDFs are generated in a private temporary file, streamed with no-store headers and removed on completion. The client rejects responses after an account change. Limits are 100 stays, 300 ID submissions, one concurrent generator, 16 MB aggregate source image data, 48 MB finished PDF and a 90-second processing deadline checked between images. A blocking storage read can still consume its configured timeout. Limits return a request to narrow the range, never a silently truncated report. Storage read failures fail the export instead of omitting an available ID.

Each uploaded ID is fitted in full onto exactly one dedicated PDF page, including legacy tall images and multi-page composites. Wide IDs use landscape A4; other IDs use portrait A4. Images preserve their proportions and are never sliced or cropped across pages. Stay summaries remain separate from the ID pages.

Export copies are bounded to 1800 x 2600 pixels and JPEG quality 82, embedded as compressed JPEG/DCT bytes. If a copy still exceeds 750 KiB, one further pass bounds it to 1440 x 2100 at quality 78. There is no repeated quality-reduction loop. This avoids the former decoded-RGB/Flate image inflation. Private stored originals and the guest upload process are unchanged by this PDF-only correction. Regenerate previously downloaded PDFs to receive the corrected layout and compression.

## Responsiveness

- Guest-booking counts and property names use batched queries, replacing per-booking document/property lookups.
- Opening/downloading IDs or sharing invitations no longer refreshes both lists unnecessarily. Review/check-in actions still refresh the affected state.
- Guest polling does not disable the form. Successful upload feedback and the next guest slot are updated immediately after server acceptance; status refresh happens in the background.
- New image uploads are EXIF-oriented, stripped of metadata, limited to a 2400-pixel longest edge and encoded at JPEG quality 85 during the existing server sanitization pass. PDF rendering remains bounded to four pages. Existing files are not recompressed.
- This reduces private-storage transfer, subsequent viewing and export size, but does not reduce the original browser-to-server file upload. No extra client-side compression wait was introduced. Local synthetic compression measured 1,195,015 to 319,680 bytes in approximately 0.23 seconds; device/network performance will vary.

## Verification

Isolated API tests cover date overlap/exclusive checkout boundaries, leap day, invalid dates, property/status isolation, empty/oversized reports, admin-only access, guest-link denial, available/expired IDs, export audit and approval separation, temporary-file failure cleanup, concurrency and compression orientation/metadata removal. Synthetic PDFs are rendered for visual inspection. Frontend regression checks exercise date selection, review navigation, authenticated download, owner/staff restrictions, invitation routing and immediate upload success while the status refresh is delayed.

The PDF is an operational register, not an assertion of statutory compliance or automated ID authenticity. No live credentials/documents are used in these tests. Physical Android/iPhone download/share checks and live-server timing remain deployment checks.
