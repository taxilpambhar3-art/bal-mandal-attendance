package com.balmandal.attendance;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;

import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;
import androidx.core.content.ContextCompat;

public final class NotificationHelper {
    public static final String CHANNEL_ID = "bal_mandal_alerts";
    public static final String CHANNEL_NAME = "Bal Mandal Events & Alerts";
    public static final String PREFS_NAME = "bal_mandal_prefs";
    public static final String KEY_COOKIE = "session_cookie";
    public static final String KEY_LAST_NOTIF_ID = "last_notified_id";
    public static final String BASE_URL = "https://web-production-5d74f78e.up.railway.app";

    private NotificationHelper() {}

    public static void ensureChannel(Context context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationManager nm = context.getSystemService(NotificationManager.class);
            if (nm != null && nm.getNotificationChannel(CHANNEL_ID) == null) {
                NotificationChannel channel = new NotificationChannel(
                        CHANNEL_ID,
                        CHANNEL_NAME,
                        NotificationManager.IMPORTANCE_HIGH
                );
                channel.setDescription("Notifications for Bal Mandal events, schedules, and announcements.");
                channel.enableVibration(true);
                nm.createNotificationChannel(channel);
            }
        }
    }

    public static boolean isPermissionGranted(Context context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return NotificationManagerCompat.from(context).areNotificationsEnabled();
    }

    public static int getLastNotifiedId(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        return prefs.getInt(KEY_LAST_NOTIF_ID, 0);
    }

    public static void setLastNotifiedId(Context context, int id) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        int current = prefs.getInt(KEY_LAST_NOTIF_ID, 0);
        if (id > current) {
            prefs.edit().putInt(KEY_LAST_NOTIF_ID, id).apply();
        }
    }

    public static void show(Context context, int notifId, String title, String message, String linkUrl) {
        if (!isPermissionGranted(context)) {
            return;
        }
        ensureChannel(context);

        String targetUrl = BASE_URL + "/";
        if (linkUrl != null && !linkUrl.trim().isEmpty()) {
            String trimmed = linkUrl.trim();
            if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
                targetUrl = trimmed;
            } else if (trimmed.startsWith("/")) {
                targetUrl = BASE_URL + trimmed;
            }
        }

        Intent intent = new Intent(context, MainActivity.class);
        intent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        intent.putExtra("open_url", targetUrl);

        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pendingIntent = PendingIntent.getActivity(
                context,
                notifId > 0 ? notifId : (int) (System.currentTimeMillis() & 0xffff),
                intent,
                flags
        );

        String cleanTitle = (title != null && !title.trim().isEmpty()) ? title.trim() : "Bal Mandal Notification";
        String cleanBody = (message != null && !message.trim().isEmpty())
                ? message.trim().replace("\n\n", " • ")
                : "New update available. Tap to view.";

        NotificationCompat.Builder builder = new NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle(cleanTitle)
                .setContentText(cleanBody)
                .setStyle(new NotificationCompat.BigTextStyle().bigText(cleanBody))
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setDefaults(NotificationCompat.DEFAULT_ALL)
                .setAutoCancel(true)
                .setContentIntent(pendingIntent);

        int displayId = notifId > 0 ? notifId : (int) (System.currentTimeMillis() % 100000);
        try {
            NotificationManagerCompat.from(context).notify(displayId, builder.build());
            if (notifId > 0) {
                setLastNotifiedId(context, notifId);
            }
        } catch (SecurityException ignored) {}
    }
}
