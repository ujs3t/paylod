import java.io.File;

import brut.androlib.src.SmaliBuilder;
import brut.directory.ExtFile;

/**
 * Assembles a smali folder into a dex file using apktool's own SmaliBuilder.
 * Usage: AssembleSmali <smali_dir> <out.dex> [apiLevel]
 */
public class AssembleSmali {
    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("usage: AssembleSmali <smali_dir> <out.dex> [apiLevel]");
            System.exit(2);
        }
        File dir = new File(args[0]);
        File out = new File(args[1]);
        int api = args.length > 2 ? Integer.parseInt(args[2]) : 26;
        if (out.exists() && !out.delete()) {
            throw new IllegalStateException("cannot delete " + out);
        }
        SmaliBuilder.build(new ExtFile(dir), out, api);
        System.out.println("wrote " + out + " (" + out.length() + " bytes)");
    }
}
