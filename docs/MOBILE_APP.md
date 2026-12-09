# SmartBiz on mobile

SmartBiz is a **Progressive Web App (PWA)**: the same live website installs on phones like a
normal app, with its own icon, full screen, app shortcuts (New Sale, Products, Ledger) and an
offline page. Every update you deploy reaches all phones immediately, with no app-store review.

## Option A — Install from the browser (free, works today)

- **Android (Chrome):** open your SmartBiz URL → menu ⋮ → **Install app** / **Add to Home screen**.
- **iPhone (Safari):** open the URL → **Share** → **Add to Home Screen**.

## Option B — Publish on Google Play (Trusted Web Activity)

A TWA wraps the PWA in a real Android app (`.aab`) that you upload to Google Play.
No Android code is needed. One-time Google Play developer registration fee applies (25 USD).

1. Make sure the site is live on HTTPS (Render gives you this) and works on your phone.
2. Go to https://www.pwabuilder.com, enter your SmartBiz URL, click **Package for stores → Android**.
3. Choose a package id, e.g. `com.yourname.smartbiz`, and download the package.
   It contains the `.aab` file and a signing key — **back up the key**; you need it for every update.
4. PWABuilder shows the app's **SHA-256 fingerprint**. On Render → Environment add:
   ```
   SMARTBIZ_ANDROID_PACKAGE=com.yourname.smartbiz
   SMARTBIZ_ANDROID_SHA256=AB:CD:...:EF
   ```
   (If Google Play App Signing is used, also add Play's fingerprint, comma-separated.)
   SmartBiz then serves `/.well-known/assetlinks.json` automatically, which removes the browser
   address bar inside the app.
5. Create the app in Google Play Console, upload the `.aab`, fill the store listing and
   privacy policy, and submit.

The command-line alternative to PWABuilder is Google's **Bubblewrap**
(`npm i -g @bubblewrap/cli`, then `bubblewrap init --manifest https://your-url/static/manifest.webmanifest`).

## Option C — iOS App Store

Apple does not accept plain web wrappers easily. Use Option A on iPhone, or later build a
native shell (e.g. Capacitor) with extra native features such as a camera barcode scanner.

## What works offline?

Static files and an offline notice. Sales, stock and ledgers always need the internet, on purpose:
it guarantees every device sees the same stock and nothing is lost or double-sold.
