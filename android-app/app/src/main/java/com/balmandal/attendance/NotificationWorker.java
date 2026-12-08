package com.balmandal.attendance;

import android.content.Context;
import android.content.SharedPreferences;

import androidx.annotation.NonNull;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

public class NotificationWorker extends Worker {

    public NotificationWorker(@NonNull Context context, @NonNull WorkerParameters params) {
        super(context, params);
    }

    @NonNull
    @Override
    public Result doWork() {
        Context ctx = getApplicationContext();
        if (!NotificationHelper.isPermissionGranted(ctx)) {
            return Result.success();
        }

        SharedPreferences prefs = ctx.getSharedPreferences(NotificationHelper.PREFS_NAME, Context.MODE_PRIVATE);
        String cookie = prefs.getString(NotificationHelper.KEY_COOKIE, "");
        if (cookie == null || cookie.trim().isEmpty()) {
            return Result.success();
        }

        HttpURLConnection conn = null;
        try {
            URL url = new URL(NotificationHelper.BASE_URL + "/api/notifications");
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(10000);
            conn.setRequestProperty("Cookie", cookie);
            conn.setRequestProperty("Accept", "application/json");

            int status = conn.getResponseCode();
            if (status != 200) {
                return Result.success();
            }

            StringBuilder sb = new StringBuilder();
            try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = br.readLine()) != null) {
                    sb.append(line);
                }
            }

            JSONObject json = new JSONObject(sb.toString());
            JSONArray list = json.optJSONArray("notifications");
            if (list == null || list.length() == 0) {
                return Result.success();
            }

            int lastNotifiedId = NotificationHelper.getLastNotifiedId(ctx);
            int maxSeenId = lastNotifiedId;
            int shownCount = 0;

            for (int i = 0; i < list.length(); i++) {
                JSONObject item = list.optJSONObject(i);
                if (item == null) continue;
                int nid = item.optInt("id", 0);
                boolean isRead = item.optBoolean("is_read", false);
                if (nid > maxSeenId) {
                    maxSeenId = nid;
                }
                if (nid > lastNotifiedId && !isRead && shownCount < 3) {
                    String title = item.optString("title", "Bal Mandal Event");
                    String msg = item.optString("message", "");
                    String linkUrl = item.optString("link_url", "/");
                    NotificationHelper.show(ctx, nid, title, msg, linkUrl);
                    shownCount++;
                }
            }
            if (maxSeenId > lastNotifiedId) {
                NotificationHelper.setLastNotifiedId(ctx, maxSeenId);
            }
        } catch (Exception ignored) {
            return Result.retry();
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
        return Result.success();
    }
}
