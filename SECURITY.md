# Security and privacy

Store personal data under `private/` and back it up separately from Git. Ignore rules and the staged-file audit reduce accidental publication; they are not encryption and cannot remove previously committed data.

Processing is local. Inputs are read-only and rejected if they contain symlinks. Never execute binary input.

Report bugs with a minimal synthetic reproducer. No private vulnerability-reporting channel is configured yet; do not post sensitive details publicly. Maintainers should configure private reporting when the repository is hosted.
