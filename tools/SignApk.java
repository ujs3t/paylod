import java.io.File;
import java.io.FileInputStream;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;

/**
 * Minimal APK signer/verifier built on the official apksig library
 * (v1 + v2 + v3 signature schemes).
 *
 * Usage:
 *   SignApk sign   <in.apk> <out.apk> <keystore> <storePass> <alias> <keyPass>
 *   SignApk verify <apk>
 */
public class SignApk {

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("usage: SignApk sign <in> <out> <ks> <storePass> <alias> <keyPass>");
            System.err.println("       SignApk verify <apk>");
            System.exit(2);
        }
        String cmd = args[0];
        if ("verify".equals(cmd)) {
            File apk = new File(args[1]);
            ApkVerifier.Result result = new ApkVerifier.Builder(apk).build().verify();
            System.out.println("verified   : " + result.isVerified());
            System.out.println("signer     : " + result.getSignerCertificates().size() + " cert(s)");
            for (Object w : result.getWarnings()) {
                System.out.println("warning    : " + w);
            }
            for (Object e : result.getErrors()) {
                System.out.println("ERROR      : " + e);
            }
            if (!result.isVerified()) {
                System.exit(1);
            }
            System.out.println("OK");
            return;
        }
        if ("sign".equals(cmd)) {
            if (args.length < 7) {
                System.err.println("usage: SignApk sign <in> <out> <ks> <storePass> <alias> <keyPass>");
                System.exit(2);
            }
            File in = new File(args[1]);
            File out = new File(args[2]);
            String ksPath = args[3];
            String storePass = args[4];
            String alias = args[5];
            String keyPass = args[6];

            KeyStore ks = KeyStore.getInstance("JKS");
            try (FileInputStream fis = new FileInputStream(ksPath)) {
                ks.load(fis, storePass.toCharArray());
            }
            PrivateKey key = (PrivateKey) ks.getKey(alias, keyPass.toCharArray());
            java.security.cert.Certificate[] chain = ks.getCertificateChain(alias);
            if (key == null || chain == null || chain.length == 0) {
                throw new IllegalStateException("key/cert not found in keystore");
            }
            List<X509Certificate> certs = new ArrayList<X509Certificate>();
            for (java.security.cert.Certificate c : chain) {
                certs.add((X509Certificate) c);
            }
            ApkSigner.SignerConfig signerConfig =
                    new ApkSigner.SignerConfig.Builder("oclock", key, certs).build();
            ApkSigner signer = new ApkSigner.Builder(Arrays.asList(signerConfig))
                    .setInputApk(in)
                    .setOutputApk(out)
                    .setV1SigningEnabled(true)
                    .setV2SigningEnabled(true)
                    .setV3SigningEnabled(true)
                    .build();
            signer.sign();
            System.out.println("signed -> " + out.getPath());
            return;
        }
        System.err.println("unknown command: " + cmd);
        System.exit(2);
    }
}
