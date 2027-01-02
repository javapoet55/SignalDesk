# Scheduled strategy delivery to Google Drive

Successful scheduled strategy runs queue their signals.csv for delivery. Manual runs and failed runs are excluded. Runs without a signals.csv do not queue an export.

Names use the strategy name and the run start time in America/Los_Angeles, for example `nqqe_scanner, 02-Jan-2027 06-20-00 PST.csv`. Daylight saving time automatically uses PDT. The original run time is retained on retries.

Railway requires GOOGLE_DRIVE_CLIENT_ID, GOOGLE_DRIVE_CLIENT_SECRET, GOOGLE_DRIVE_REFRESH_TOKEN and GOOGLE_DRIVE_FOLDER_ID. Supply OAuth credentials authorized by the destination Google account for the Drive API. Store credentials only in Railway variables. The ChatGPT Google Drive connection does not grant the Railway process background access. Never paste tokens into chat or commit them.

Pending delivery is recorded beside local results in drive_delivery.json. A dedicated worker processes one delivery per cycle without blocking the scheduler. Failures retry after five minutes. A generated Drive file ID is persisted before upload to avoid duplicates after uncertain network responses or server restarts. Local outputs are preserved. Existing historical runs are not exported retroactively.

The folder must be writable by the authorized account. Live authorization and delivery must be verified before announcing this feature as active. Current tests use mocked network requests.

Configured destination for this installation is https://drive.google.com/drive/folders/16R_Nh5zwgHBqcUEGw2EhAuhOEsnJi4pr, owned by jsriramk@gmail.com. Railway has the folder ID configured. OAuth client ID, client secret and an offline refresh token for this account remain required. A drive.file authorization must explicitly authorize this folder through Google Picker, or the application must create its own authorized folder. A folder created by another app is not automatically accessible under drive.file.
