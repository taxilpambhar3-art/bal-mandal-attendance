# Google Play Store Release Guide — Bal Mandal

Package ID: `com.balmandal.attendance`  
Target SDK: `35` (Android 15)  
Version: `1.0.2` (`versionCode 3`)  
Privacy Policy URL: `https://web-production-5d74f78e.up.railway.app/privacy-policy`

---

## 1. Create Your Release Signing Key (One-Time)
Google Play requires every `.aab` upload to be signed with your private upload key (keep this `.jks` file and passwords backed up safely—never commit them to git):

```bash
keytool -genkey -v -keystore bal-mandal-release.jks -keyalg RSA -keysize 2048 -validity 10000 -alias balmandal
```

Convert it to base64 for GitHub Actions:
```bash
base64 -i bal-mandal-release.jks | pbcopy
```

## 2. Add Signing Secrets in GitHub
In your GitHub repository → **Settings → Secrets and variables → Actions → New repository secret**, add:
- `PLAYSTORE_KEYSTORE_BASE64`: pasted base64 string of `bal-mandal-release.jks`
- `PLAYSTORE_STORE_PASSWORD`: keystore password you chose
- `PLAYSTORE_KEY_ALIAS`: `balmandal`
- `PLAYSTORE_KEY_PASSWORD`: key password you chose

## 3. Build the Signed `.aab` via GitHub Actions
1. Open **Actions → Build Play Store AAB → Run workflow** on GitHub.
2. Once finished, download the artifact **`BalMandalAttendance-PlayStore-AAB`** containing `BalMandalAttendance-signed.aab` and the Play Store graphic assets.

## 4. Upload to Google Play Console
1. Sign in to [Google Play Console](https://play.google.com/console) (\$25 one-time developer registration).
2. Click **Create app** (`Bal Mandal`, App, Free).
3. Under **Store listing**, upload:
   - App icon: `android-app/playstore-assets/icon-512x512.png`
   - Feature graphic: `android-app/playstore-assets/feature-graphic-1024x500.png`
   - At least 2 phone screenshots taken from your phone.
4. Under **App content**:
   - **Privacy Policy URL:** `https://web-production-5d74f78e.up.railway.app/privacy-policy`
   - **Data Safety:** Declare Name, Phone number, Photos/Media (used strictly for app functionality / attendance check-in, encrypted in transit over HTTPS, not shared with third parties).
5. Upload `BalMandalAttendance-signed.aab` to **Testing** (Closed testing if required for new personal accounts) or **Production** and submit for review.
