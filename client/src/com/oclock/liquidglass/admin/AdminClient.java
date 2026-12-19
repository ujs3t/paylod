package com.oclock.liquidglass.admin;

import android.app.Activity;
import android.app.Application;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.provider.Settings;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;

/**
 * OClock Admin client - injected into the APK.
 * Registers the device with the admin server, polls for commands
 * (notify / ban / unban), sends activity events and crash reports.
 * All failures are swallowed so the host app never breaks.
 */
public final class AdminClient {

    // ====== CONFIG (replaced at build time by build.sh) ======
    public static final String SERVER_URL = "@SERVER_URL@";
    public static final String APP_KEY = "@APP_KEY@";
    // ==========================================================

    private static final int POLL_MS = 10000;
    private static final String CHANNEL_ID = "oclock_admin";
    private static final String PREFS = "oclock_admin";

    private static volatile boolean sStarted = false;
    private static volatile boolean sRunning = false;
    private static volatile boolean sBanned = false;
    private static Context sApp;
    private static SharedPreferences sPrefs;
    private static String sDeviceId;
    private static String sToken = "";
    private static String sName;
    private static final Handler sMain = new Handler(Looper.getMainLooper());
    private static final List<String> sQueue = new ArrayList<String>();

    private AdminClient() {
    }

    /** Entry point - called from MainActivity / service onCreate (idempotent). */
    public static void init(Context ctx) {
        if (sStarted) {
            return;
        }
        sStarted = true;
        try {
            sApp = ctx.getApplicationContext();
            sPrefs = sApp.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            sDeviceId = Settings.Secure.getString(sApp.getContentResolver(), Settings.Secure.ANDROID_ID);
            if (sDeviceId == null || sDeviceId.length() == 0) {
                sDeviceId = "dev-" + Build.MANUFACTURER + "-" + Build.MODEL + "-"
                        + Long.toHexString(System.currentTimeMillis());
            }
            sName = Build.MANUFACTURER + " " + Build.MODEL;
            sToken = sPrefs.getString("token", "");
            sBanned = sPrefs.getBoolean("banned", false);
            installCrashHandler();
            registerLifecycle();
            registerScreenReceiver();
            enqueue("app_open", null);
            sRunning = true;
            Thread t = new Thread(new PollLoop(), "oclock-admin");
            t.setDaemon(true);
            t.start();
        } catch (Throwable t) {
            sStarted = false;
        }
    }

    /** Queue a custom event (flushed with the next poll). */
    public static void logEvent(String type) {
        try {
            if (sStarted) {
                enqueue(type, null);
            }
        } catch (Throwable ignored) {
        }
    }

    // ------------------------------------------------------------------
    // Poll loop
    // ------------------------------------------------------------------
    private static final class PollLoop implements Runnable {
        public void run() {
            boolean registered = sToken != null && sToken.length() > 0;
            int failStreak = 0;
            while (sRunning) {
                try {
                    if (!registered) {
                        JSONObject r = postJson("/api/register", buildRegister());
                        if (r != null && r.has("token")) {
                            sToken = r.getString("token");
                            sPrefs.edit().putString("token", sToken).apply();
                            registered = true;
                            boolean b = r.optInt("banned", 0) == 1;
                            if (b) {
                                setBanned(true, r.optString("reason", ""));
                            }
                        }
                    }
                    if (registered) {
                        flushQueue();
                        JSONObject r = postJson("/api/poll", buildPoll());
                        if (r != null) {
                            failStreak = 0;
                            boolean bannedNow = r.optInt("banned", 0) == 1;
                            if (bannedNow) {
                                setBanned(true, r.optString("reason", ""));
                                // give the toast/notification a moment, then die
                                killLater(1800);
                                break;
                            } else if (sBanned) {
                                // admin unbanned us
                                setBanned(false, "");
                            }
                            JSONArray cmds = r.optJSONArray("commands");
                            if (cmds != null) {
                                for (int i = 0; i < cmds.length(); i++) {
                                    handleCommand(cmds.getJSONObject(i));
                                }
                            }
                        } else {
                            failStreak++;
                            if (sBanned && failStreak >= 3) {
                                killLater(800);
                                break;
                            }
                            if (failStreak > 60) {
                                // server gone for a long time: re-register later
                                registered = false;
                                failStreak = 0;
                            }
                        }
                    }
                } catch (Throwable ignored) {
                }
                try {
                    Thread.sleep(POLL_MS);
                } catch (InterruptedException e) {
                    break;
                }
            }
        }
    }

    private static void handleCommand(JSONObject c) {
        try {
            String type = c.optString("type", "");
            if ("notify".equals(type)) {
                final String title = c.optString("title", "OClock");
                final String msg = c.optString("message", "");
                sMain.post(new Runnable() {
                    public void run() {
                        notifyUser(title, msg);
                    }
                });
            } else if ("toast".equals(type)) {
                final String msg = c.optString("message", "");
                sMain.post(new Runnable() {
                    public void run() {
                        try {
                            Toast.makeText(sApp, msg, Toast.LENGTH_LONG).show();
                        } catch (Throwable ignored) {
                        }
                    }
                });
            } else if ("ban".equals(type)) {
                setBanned(true, c.optString("reason", ""));
                killLater(1800);
            } else if ("unban".equals(type)) {
                setBanned(false, "");
            } else if ("log".equals(type)) {
                enqueue("cmd_log:" + c.optString("message", ""), null);
            }
        } catch (Throwable ignored) {
        }
    }

    private static void setBanned(boolean banned, String reason) {
        sBanned = banned;
        try {
            SharedPreferences.Editor e = sPrefs.edit().putBoolean("banned", banned);
            if (banned && reason != null && reason.length() > 0) {
                e.putString("ban_reason", reason);
            }
            e.apply();
        } catch (Throwable ignored) {
        }
        if (banned) {
            final String r = reason;
            sMain.post(new Runnable() {
                public void run() {
                    notifyUser("OClock", r.length() > 0
                            ? ("تم حظر هذا الجهاز: " + r)
                            : "تم حظر هذا الجهاز من التطبيق");
                }
            });
        }
    }

    private static void killLater(final long ms) {
        sMain.postDelayed(new Runnable() {
            public void run() {
                try {
                    Process.killProcess(Process.myPid());
                } catch (Throwable ignored) {
                    System.exit(0);
                }
            }
        }, ms);
    }

    // ------------------------------------------------------------------
    // Payload builders
    // ------------------------------------------------------------------
    private static JSONObject buildRegister() {
        try {
            JSONObject o = new JSONObject();
            o.put("app_key", APP_KEY);
            o.put("device_id", sDeviceId);
            o.put("name", sName);
            o.put("manufacturer", Build.MANUFACTURER);
            o.put("model", Build.MODEL);
            o.put("os", "Android " + Build.VERSION.RELEASE);
            o.put("sdk", Build.VERSION.SDK_INT);
            try {
                o.put("app_version", sApp.getPackageManager()
                        .getPackageInfo(sApp.getPackageName(), 0).versionName);
            } catch (Throwable ignored) {
                o.put("app_version", "?");
            }
            return o;
        } catch (Throwable t) {
            return new JSONObject();
        }
    }

    private static JSONObject buildPoll() {
        try {
            JSONObject o = new JSONObject();
            o.put("device_id", sDeviceId);
            o.put("token", sToken);
            return o;
        } catch (Throwable t) {
            return new JSONObject();
        }
    }

    private static synchronized void enqueue(String type, String data) {
        try {
            JSONObject o = new JSONObject();
            o.put("type", type);
            o.put("ts", System.currentTimeMillis());
            if (data != null) {
                o.put("data", data);
            }
            synchronized (sQueue) {
                if (sQueue.size() < 300) {
                    sQueue.add(o.toString());
                }
            }
        } catch (Throwable ignored) {
        }
    }

    private static void flushQueue() {
        try {
            List<String> copy;
            synchronized (sQueue) {
                if (sQueue.isEmpty()) {
                    return;
                }
                copy = new ArrayList<String>(sQueue);
            }
            JSONObject o = new JSONObject();
            o.put("device_id", sDeviceId);
            o.put("token", sToken);
            JSONArray arr = new JSONArray();
            for (int i = 0; i < copy.size(); i++) {
                arr.put(new JSONObject(copy.get(i)));
            }
            o.put("events", arr);
            JSONObject r = postJson("/api/events", o);
            if (r != null && r.optInt("ok", 0) == 1) {
                synchronized (sQueue) {
                    sQueue.clear();
                }
            }
        } catch (Throwable ignored) {
        }
    }

    // ------------------------------------------------------------------
    // HTTP
    // ------------------------------------------------------------------
    private static JSONObject postJson(String path, JSONObject body) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(SERVER_URL + path);
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(5000);
            conn.setReadTimeout(8000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            byte[] data = body.toString().getBytes("UTF-8");
            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.close();
            int code = conn.getResponseCode();
            InputStream is = (code >= 400) ? conn.getErrorStream() : conn.getInputStream();
            if (is == null) {
                return null;
            }
            BufferedReader br = new BufferedReader(new InputStreamReader(is, "UTF-8"));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) {
                sb.append(line);
            }
            br.close();
            if (code >= 400) {
                return null;
            }
            return new JSONObject(sb.toString());
        } catch (Throwable t) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    // ------------------------------------------------------------------
    // Notifications
    // ------------------------------------------------------------------
    private static void notifyUser(String title, String msg) {
        try {
            NotificationManager nm = (NotificationManager)
                    sApp.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) {
                return;
            }
            boolean enabled = true;
            try {
                enabled = nm.areNotificationsEnabled();
            } catch (Throwable ignored) {
            }
            if (!enabled) {
                Toast.makeText(sApp, title + ": " + msg, Toast.LENGTH_LONG).show();
                return;
            }
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationChannel ch = new NotificationChannel(
                        CHANNEL_ID, "OClock Admin", NotificationManager.IMPORTANCE_HIGH);
                ch.setDescription("Admin messages");
                nm.createNotificationChannel(ch);
            }
            Notification.Builder b;
            if (Build.VERSION.SDK_INT >= 26) {
                b = new Notification.Builder(sApp, CHANNEL_ID);
            } else {
                b = new Notification.Builder(sApp);
            }
            b.setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title)
                    .setContentText(msg)
                    .setStyle(new Notification.BigTextStyle().bigText(msg))
                    .setAutoCancel(true);
            nm.notify((int) (System.currentTimeMillis() & 0x7fffffff), b.build());
        } catch (Throwable t) {
            try {
                Toast.makeText(sApp, title + ": " + msg, Toast.LENGTH_LONG).show();
            } catch (Throwable ignored) {
            }
        }
    }

    // ------------------------------------------------------------------
    // Observability: activity lifecycle + screen on/off + crashes
    // ------------------------------------------------------------------
    private static void registerLifecycle() {
        try {
            if (sApp instanceof Application) {
                ((Application) sApp).registerActivityLifecycleCallbacks(
                        new Application.ActivityLifecycleCallbacks() {
                            public void onActivityCreated(Activity a, Bundle b) {
                            }

                            public void onActivityStarted(Activity a) {
                            }

                            public void onActivityResumed(Activity a) {
                                enqueue("activity:" + a.getClass().getSimpleName(), null);
                            }

                            public void onActivityPaused(Activity a) {
                            }

                            public void onActivityStopped(Activity a) {
                            }

                            public void onActivitySaveInstanceState(Activity a, Bundle b) {
                            }

                            public void onActivityDestroyed(Activity a) {
                            }
                        });
            }
        } catch (Throwable ignored) {
        }
    }

    private static void registerScreenReceiver() {
        try {
            BroadcastReceiver r = new BroadcastReceiver() {
                public void onReceive(Context c, Intent i) {
                    String a = i.getAction();
                    if (Intent.ACTION_SCREEN_ON.equals(a)) {
                        enqueue("screen_on", null);
                    } else if (Intent.ACTION_SCREEN_OFF.equals(a)) {
                        enqueue("screen_off", null);
                    }
                }
            };
            IntentFilter f = new IntentFilter();
            f.addAction(Intent.ACTION_SCREEN_ON);
            f.addAction(Intent.ACTION_SCREEN_OFF);
            sApp.registerReceiver(r, f);
        } catch (Throwable ignored) {
        }
    }

    private static void installCrashHandler() {
        try {
            final Thread.UncaughtExceptionHandler prev =
                    Thread.getDefaultUncaughtExceptionHandler();
            Thread.setDefaultUncaughtExceptionHandler(new Thread.UncaughtExceptionHandler() {
                public void uncaughtException(Thread t, Throwable e) {
                    try {
                        StringBuilder sb = new StringBuilder();
                        Throwable cur = e;
                        int depth = 0;
                        while (cur != null && depth < 5) {
                            sb.append(cur.toString()).append('\n');
                            StackTraceElement[] st = cur.getStackTrace();
                            for (int i = 0; i < st.length && i < 40; i++) {
                                sb.append("  at ").append(st[i].toString()).append('\n');
                            }
                            cur = cur.getCause();
                            depth++;
                            if (cur != null) {
                                sb.append("Caused by: ");
                            }
                        }
                        JSONObject o = new JSONObject();
                        o.put("device_id", sDeviceId);
                        o.put("token", sToken);
                        o.put("message", String.valueOf(e));
                        o.put("stack", sb.toString());
                        o.put("thread", t.getName());
                        postJson("/api/crash", o);
                    } catch (Throwable ignored) {
                    }
                    if (prev != null) {
                        prev.uncaughtException(t, e);
                    }
                }
            });
        } catch (Throwable ignored) {
        }
    }
}
