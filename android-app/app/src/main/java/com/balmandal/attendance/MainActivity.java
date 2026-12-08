package com.balmandal.attendance;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.DownloadManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintManager;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.ProgressBar;
import android.widget.Toast;

import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;
import androidx.work.Constraints;
import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.NetworkType;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

public class MainActivity extends AppCompatActivity {

    private static final String APP_URL = "https://web-production-5d74f78e.up.railway.app/";
    private static final int CAMERA_PERMISSION_CODE = 101;
    private static final int FILE_CHOOSER_CODE = 102;
    private static final int NOTIFICATION_PERMISSION_CODE = 103;
    private static final String WORK_NAME = "BalMandalNotificationSync";

    private WebView webView;
    private SwipeRefreshLayout swipeRefresh;
    private ProgressBar progressBar;
    private ValueCallback<Uri[]> uploadMessage;
    private PermissionRequest pendingPermissionRequest;
    private String appVersionName = "1.0.5";
    private int appVersionCode = 6;

    public class BalMandalBridge {
        @JavascriptInterface
        public String getAppVersion() {
            return appVersionName;
        }

        @JavascriptInterface
        public int getAppVersionCode() {
            return appVersionCode;
        }

        @JavascriptInterface
        public void openExternalUrl(final String url) {
            runOnUiThread(() -> {
                if (url == null || url.trim().isEmpty()) return;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url.trim())));
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "Cannot open link: " + e.getMessage(), Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface
        public boolean isNotificationGranted() {
            return NotificationHelper.isPermissionGranted(MainActivity.this);
        }

        @JavascriptInterface
        public void requestNotificationPermission() {
            runOnUiThread(() -> {
                if (NotificationHelper.isPermissionGranted(MainActivity.this)) {
                    Toast.makeText(MainActivity.this, "Mobile notifications are enabled!", Toast.LENGTH_SHORT).show();
                    notifyWebPermissionState(true);
                    return;
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    if (ActivityCompat.shouldShowRequestPermissionRationale(MainActivity.this, Manifest.permission.POST_NOTIFICATIONS)
                            || ContextCompat.checkSelfPermission(MainActivity.this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                        ActivityCompat.requestPermissions(
                                MainActivity.this,
                                new String[]{Manifest.permission.POST_NOTIFICATIONS},
                                NOTIFICATION_PERMISSION_CODE
                        );
                        return;
                    }
                }
                try {
                    Intent settingsIntent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
                    startActivity(settingsIntent);
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "Please enable notifications in Phone Settings -> Apps -> Bal Mandal", Toast.LENGTH_LONG).show();
                }
            });
        }

        @JavascriptInterface
        public void showNotification(final int notifId, final String title, final String message, final String linkUrl) {
            runOnUiThread(() -> NotificationHelper.show(MainActivity.this, notifId, title, message, linkUrl));
        }

        @JavascriptInterface
        public void printPage(final String jobTitle) {
            runOnUiThread(() -> {
                try {
                    PrintManager printManager = (PrintManager) getSystemService(Context.PRINT_SERVICE);
                    if (printManager == null) {
                        Toast.makeText(MainActivity.this, "Print service not available on this device", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    String safeTitle = (jobTitle != null && !jobTitle.trim().isEmpty())
                            ? jobTitle.trim()
                            : "Bal Mandal Report";
                    PrintDocumentAdapter adapter = webView.createPrintDocumentAdapter(safeTitle);
                    printManager.print(safeTitle, adapter, new PrintAttributes.Builder().build());
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "Print failed: " + e.getMessage(), Toast.LENGTH_LONG).show();
                }
            });
        }

        @JavascriptInterface
        public void saveCsv(final String filename, final String csvContent) {
            try {
                String cleanName = (filename != null && !filename.trim().isEmpty())
                        ? filename.replaceAll("[^a-zA-Z0-9._-]", "_")
                        : "bal_mandal_report.csv";
                if (!cleanName.toLowerCase().endsWith(".csv")) {
                    cleanName += ".csv";
                }
                final String finalName = cleanName;
                final byte[] bytes = (csvContent != null ? csvContent : "").getBytes(StandardCharsets.UTF_8);

                File exportDir = new File(getCacheDir(), "exports");
                if (!exportDir.exists()) {
                    exportDir.mkdirs();
                }
                File cacheFile = new File(exportDir, finalName);
                try (FileOutputStream fos = new FileOutputStream(cacheFile)) {
                    fos.write(bytes);
                }

                boolean savedToDownloads = false;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    try {
                        ContentValues values = new ContentValues();
                        values.put(MediaStore.Downloads.DISPLAY_NAME, finalName);
                        values.put(MediaStore.Downloads.MIME_TYPE, "text/csv");
                        values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                        ContentResolver resolver = getContentResolver();
                        Uri downloadUri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                        if (downloadUri != null) {
                            try (OutputStream os = resolver.openOutputStream(downloadUri)) {
                                if (os != null) {
                                    os.write(bytes);
                                    savedToDownloads = true;
                                }
                            }
                        }
                    } catch (Exception ignored) {}
                }

                final boolean downloaded = savedToDownloads;
                final Uri shareUri = FileProvider.getUriForFile(
                        MainActivity.this,
                        getPackageName() + ".fileprovider",
                        cacheFile
                );

                runOnUiThread(() -> {
                    Toast.makeText(
                            MainActivity.this,
                            downloaded ? ("Saved to Downloads: " + finalName) : ("Export ready: " + finalName),
                            Toast.LENGTH_LONG
                    ).show();
                    try {
                        Intent shareIntent = new Intent(Intent.ACTION_SEND);
                        shareIntent.setType("text/csv");
                        shareIntent.putExtra(Intent.EXTRA_STREAM, shareUri);
                        shareIntent.putExtra(Intent.EXTRA_SUBJECT, finalName);
                        shareIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                        startActivity(Intent.createChooser(shareIntent, "Open / Save Excel CSV"));
                    } catch (Exception ignored) {}
                });
            } catch (Exception e) {
                runOnUiThread(() ->
                        Toast.makeText(MainActivity.this, "Export failed: " + e.getMessage(), Toast.LENGTH_LONG).show()
                );
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        NotificationHelper.ensureChannel(this);

        try {
            PackageInfo pInfo = getPackageManager().getPackageInfo(getPackageName(), 0);
            if (pInfo.versionName != null) {
                appVersionName = pInfo.versionName;
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                appVersionCode = (int) pInfo.getLongVersionCode();
            } else {
                appVersionCode = pInfo.versionCode;
            }
        } catch (Exception ignored) {}

        webView = findViewById(R.id.webView);
        swipeRefresh = findViewById(R.id.swipeRefresh);
        progressBar = findViewById(R.id.progressBar);

        checkPermissions();
        scheduleNotificationWorker();

        WebSettings webSettings = webView.getSettings();
        webSettings.setJavaScriptEnabled(true);
        webSettings.setDomStorageEnabled(true);
        webSettings.setDatabaseEnabled(true);
        webSettings.setAllowFileAccess(true);
        webSettings.setAllowContentAccess(true);
        webSettings.setMediaPlaybackRequiresUserGesture(false);
        webSettings.setCacheMode(WebSettings.LOAD_DEFAULT);
        webSettings.setUserAgentString(
                webSettings.getUserAgentString() + " BalMandalApp/" + appVersionName + " (build:" + appVersionCode + ")"
        );

        webView.addJavascriptInterface(new BalMandalBridge(), "BalMandalNative");

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, true);

        swipeRefresh.setColorSchemeResources(R.color.brand_crimson, R.color.brand_amber);
        swipeRefresh.setOnRefreshListener(() -> webView.reload());

        webView.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (url == null) return;
            if (url.startsWith("http://") || url.startsWith("https://")) {
                try {
                    DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                    req.setMimeType(mimetype);
                    String cookies = CookieManager.getInstance().getCookie(url);
                    if (cookies != null) req.addRequestHeader("Cookie", cookies);
                    req.addRequestHeader("User-Agent", userAgent);
                    String fname = URLUtil.guessFileName(url, contentDisposition, mimetype);
                    req.setTitle(fname);
                    req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fname);
                    DownloadManager dm = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
                    if (dm != null) {
                        dm.enqueue(req);
                        Toast.makeText(MainActivity.this, "Downloading " + fname + "...", Toast.LENGTH_SHORT).show();
                        return;
                    }
                } catch (Exception ignored) {}
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                } catch (Exception ignored) {}
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, android.webkit.WebResourceRequest request) {
                String url = request.getUrl().toString();
                if ((url.startsWith("http://") || url.startsWith("https://"))
                        && !url.toLowerCase().contains(".apk")
                        && !url.contains("/download-apk/file")
                        && !url.contains("/releases/download/")) {
                    return false;
                }
                try {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(intent);
                } catch (Exception ignored) {}
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                progressBar.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                progressBar.setVisibility(View.GONE);
                swipeRefresh.setRefreshing(false);
                syncCookiesForWorker();
                view.evaluateJavascript(
                        "(function(){ window.print = function(){ if (window.BalMandalNative && window.BalMandalNative.printPage) { window.BalMandalNative.printPage(document.title || 'Bal Mandal Report'); } }; })();",
                        null
                );
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                super.onReceivedError(view, request, error);
                if (request.isForMainFrame()) {
                    progressBar.setVisibility(View.GONE);
                    swipeRefresh.setRefreshing(false);
                    String html = "<html><body style='font-family:sans-serif;text-align:center;padding:48px 20px;background:#f8fafc;color:#1e293b;'>"
                            + "<h2 style='color:#ac2b31;'>Unable to Connect</h2>"
                            + "<p style='color:#64748b;'>Please check your internet connection and try again.</p>"
                            + "<button onclick=\"window.location.href='" + APP_URL + "'\" "
                            + "style='background:#ac2b31;color:#fff;border:none;padding:12px 24px;border-radius:8px;font-size:16px;font-weight:bold;'>"
                            + "Retry Connection</button></body></html>";
                    view.loadDataWithBaseURL(APP_URL, html, "text/html", "UTF-8", null);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setProgress(newProgress);
                if (newProgress == 100) {
                    progressBar.setVisibility(View.GONE);
                }
            }

            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    if (ContextCompat.checkSelfPermission(MainActivity.this, Manifest.permission.CAMERA)
                            == PackageManager.PERMISSION_GRANTED) {
                        request.grant(request.getResources());
                    } else {
                        pendingPermissionRequest = request;
                        ActivityCompat.requestPermissions(MainActivity.this,
                                new String[]{Manifest.permission.CAMERA}, CAMERA_PERMISSION_CODE);
                    }
                });
            }

            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> filePathCallback,
                                             FileChooserParams fileChooserParams) {
                if (uploadMessage != null) {
                    uploadMessage.onReceiveValue(null);
                }
                uploadMessage = filePathCallback;
                Intent intent = fileChooserParams.createIntent();
                try {
                    startActivityForResult(intent, FILE_CHOOSER_CODE);
                } catch (Exception e) {
                    uploadMessage = null;
                    return false;
                }
                return true;
            }
        });

        String openUrl = getIntent() != null ? getIntent().getStringExtra("open_url") : null;
        if (openUrl != null && (openUrl.startsWith("http://") || openUrl.startsWith("https://"))) {
            webView.loadUrl(openUrl);
        } else if (savedInstanceState == null) {
            webView.loadUrl(APP_URL);
        } else {
            webView.restoreState(savedInstanceState);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null && webView != null) {
            String openUrl = intent.getStringExtra("open_url");
            if (openUrl != null && (openUrl.startsWith("http://") || openUrl.startsWith("https://"))) {
                webView.loadUrl(openUrl);
            }
        }
    }

    private void syncCookiesForWorker() {
        try {
            CookieManager cm = CookieManager.getInstance();
            cm.flush();
            String cookie = cm.getCookie(APP_URL);
            SharedPreferences prefs = getSharedPreferences(NotificationHelper.PREFS_NAME, MODE_PRIVATE);
            prefs.edit().putString(NotificationHelper.KEY_COOKIE, cookie != null ? cookie : "").apply();
        } catch (Exception ignored) {}
    }

    private void scheduleNotificationWorker() {
        try {
            Constraints constraints = new Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build();
            PeriodicWorkRequest workRequest = new PeriodicWorkRequest.Builder(
                    NotificationWorker.class,
                    15,
                    TimeUnit.MINUTES
            ).setConstraints(constraints).build();

            WorkManager.getInstance(this).enqueueUniquePeriodicWork(
                    WORK_NAME,
                    ExistingPeriodicWorkPolicy.KEEP,
                    workRequest
            );
        } catch (Exception ignored) {}
    }

    private void checkPermissions() {
        List<String> needed = new ArrayList<>();
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA)
                != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.CAMERA);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.POST_NOTIFICATIONS);
            }
        }
        if (!needed.isEmpty()) {
            ActivityCompat.requestPermissions(this, needed.toArray(new String[0]), CAMERA_PERMISSION_CODE);
        }
    }

    private void notifyWebPermissionState(boolean granted) {
        if (webView != null) {
            webView.evaluateJavascript(
                    "if (window.onNativeNotificationPermission) { window.onNativeNotificationPermission(" + granted + "); }",
                    null
            );
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, @NonNull String[] permissions, @NonNull int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == CAMERA_PERMISSION_CODE) {
            for (int i = 0; i < permissions.length; i++) {
                String perm = permissions[i];
                boolean granted = i < grantResults.length && grantResults[i] == PackageManager.PERMISSION_GRANTED;
                if (Manifest.permission.CAMERA.equals(perm)) {
                    if (granted) {
                        if (pendingPermissionRequest != null) {
                            pendingPermissionRequest.grant(pendingPermissionRequest.getResources());
                            pendingPermissionRequest = null;
                        }
                    } else {
                        Toast.makeText(this, "Camera permission needed for Face Recognition", Toast.LENGTH_SHORT).show();
                        if (pendingPermissionRequest != null) {
                            pendingPermissionRequest.deny();
                            pendingPermissionRequest = null;
                        }
                    }
                } else if (Manifest.permission.POST_NOTIFICATIONS.equals(perm)) {
                    notifyWebPermissionState(granted);
                }
            }
        } else if (requestCode == NOTIFICATION_PERMISSION_CODE) {
            boolean granted = grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            notifyWebPermissionState(granted);
            if (granted) {
                Toast.makeText(this, "Mobile notifications enabled!", Toast.LENGTH_SHORT).show();
            } else {
                Toast.makeText(this, "Notifications permission denied. Enable it in Phone Settings if needed.", Toast.LENGTH_LONG).show();
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER_CODE) {
            if (uploadMessage != null) {
                Uri[] results = null;
                if (resultCode == RESULT_OK && data != null) {
                    String dataString = data.getDataString();
                    if (dataString != null) {
                        results = new Uri[]{Uri.parse(dataString)};
                    }
                }
                uploadMessage.onReceiveValue(results);
                uploadMessage = null;
            }
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        syncCookiesForWorker();
    }

    @Override
    public void onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
