package io.kadius.zoomme.launcher;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.util.Base64;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Arrays;
import org.json.JSONObject;

final class RemoteManagement {
    private static final String APK_FILE = "zoomme-update.apk";

    static JSONObject settings(GatewayClient gateway) throws Exception {
        return verified(gateway.managementSettings(), "zoomme-settings-v1");
    }

    static JSONObject release(GatewayClient gateway) throws Exception {
        return verified(gateway.managementRelease(), "zoomme-release-v1");
    }

    private static JSONObject verified(byte[] data, String purpose) throws Exception {
        if (ManagementTrust.PUBLIC_KEY.isEmpty()) throw new IOException("Remote management is disabled in this build.");
        JSONObject envelope = new JSONObject(new String(data, "UTF-8"));
        byte[] payload = Base64.decode(envelope.getString("payload"), Base64.DEFAULT);
        byte[] signature = Base64.decode(envelope.getString("signature"), Base64.DEFAULT);
        PublicKey key = KeyFactory.getInstance("RSA").generatePublic(
            new X509EncodedKeySpec(Base64.decode(ManagementTrust.PUBLIC_KEY, Base64.DEFAULT)));
        Signature verifier = Signature.getInstance("SHA256withRSA");
        verifier.initVerify(key);
        verifier.update(payload);
        if (!verifier.verify(signature)) throw new IOException("Nieprawidłowy podpis.");
        JSONObject result = new JSONObject(new String(payload, "UTF-8"));
        if (!purpose.equals(result.getString("purpose"))) throw new IOException("Nieprawidłowy typ manifestu.");
        return result;
    }

    static int installedVersion(Context context) throws PackageManager.NameNotFoundException {
        return installedPackage(context).versionCode;
    }

    private static PackageInfo installedPackage(Context context) throws PackageManager.NameNotFoundException {
        return context.getPackageManager().getPackageInfo(context.getPackageName(), PackageManager.GET_SIGNATURES);
    }

    static File download(Context context, GatewayClient gateway, JSONObject release) throws Exception {
        String digest = release.getString("sha256");
        int version = release.getInt("version_code");
        int size = release.getInt("size");
        PackageInfo installed = installedPackage(context);
        if (!digest.matches("[0-9a-f]{64}") || size <= 0 || size > 4194304 || version <= installed.versionCode) {
            throw new IOException("Nieprawidłowe wydanie.");
        }
        byte[] data = gateway.managementApk(digest);
        if (data.length != size || !MessageDigest.isEqual(hexBytes(digest), MessageDigest.getInstance("SHA-256").digest(data))) {
            throw new IOException("Niezgodny plik APK.");
        }

        File temp = File.createTempFile("update-", ".apk", context.getCacheDir());
        try {
            FileOutputStream stream = new FileOutputStream(temp);
            try { stream.write(data); } finally { stream.close(); }
            PackageInfo next = context.getPackageManager().getPackageArchiveInfo(
                temp.getAbsolutePath(), PackageManager.GET_SIGNATURES);
            if (next == null || !installed.packageName.equals(next.packageName) || next.versionCode != version
                    || next.signatures == null || !Arrays.equals(installed.signatures, next.signatures)) {
                throw new IOException("APK nie pasuje do zainstalowanej aplikacji.");
            }
            File apk = new File(context.getFilesDir(), APK_FILE);
            // The API 17 installer reads a file URI. Only the verified APK is readable outside this app.
            if (!temp.setReadable(true, false) || !temp.renameTo(apk)) {
                throw new IOException("Nie udało się przygotować APK do instalacji.");
            }
            return apk;
        } finally {
            temp.delete();
        }
    }

    static void clearPackage(Context context) {
        new File(context.getFilesDir(), APK_FILE).delete();
    }

    private static byte[] hexBytes(String value) {
        byte[] bytes = new byte[value.length() / 2];
        for (int i = 0; i < bytes.length; i++) {
            bytes[i] = (byte) Integer.parseInt(value.substring(i * 2, i * 2 + 2), 16);
        }
        return bytes;
    }
}
