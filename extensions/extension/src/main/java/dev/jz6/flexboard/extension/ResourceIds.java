package dev.jz6.flexboard.extension;

import android.content.Context;

/**
 * Resource lookups by name, done so they survive the package rename.
 *
 * <p>Everything Flexboard adds to the APK — the settings screen XML, the whole icon pack — is
 * addressed by <em>name</em> at runtime rather than by a baked id, because aapt2 assigns those
 * ids during patching and they would not survive a rebuild on a different machine. That makes
 * {@code Resources#getIdentifier} load-bearing, and its third argument is the problem.
 *
 * <p>{@code getIdentifier}'s {@code defPackage} is matched against the <em>resource table's</em>
 * package name, not the application's. Those can diverge in either direction:
 * <ul>
 *   <li>{@code installAsGboardClonePatch} ships on by default and rewrites the manifest package to
 *       {@code dev.jz6.com.google.android.inputmethod.latin}, while an unrewritten
 *       {@code resources.arsc} keeps {@code com.google.android.inputmethod.latin};</li>
 *   <li>conversely, a root-mounted or split-APK install running under
 *       {@code com.google.android.inputmethod.latin} may carry a patched {@code resources.arsc}
 *       whose package name was rewritten to {@code dev.jz6.com.google.android.inputmethod.latin}.</li>
 * </ul>
 * Passing only {@code context.getPackageName()} misses whichever table carries the other name and
 * returns 0 — which as a resource id means a blank settings screen and an icon pack that resolves
 * to nothing.
 *
 * <p>Asking the runtime package name first and falling back to both {@link #STOCK_PACKAGE_NAME}
 * and {@link #PATCHED_PACKAGE_NAME} handles every combination without hardcoding ids.
 */
public final class ResourceIds {

    /**
     * Must match {@code Constants.GBOARD_PACKAGE_NAME} in the patches; the constants checker
     * holds the two together.
     */
    private static final String STOCK_PACKAGE_NAME = "com.google.android.inputmethod.latin";

    /**
     * Must match {@code Constants.GBOARD_PATCHED_PACKAGE_NAME} in the patches; the constants
     * checker holds the two together. Used when {@code resources.arsc} carries the cloned package
     * while the process runs under {@link #STOCK_PACKAGE_NAME} (e.g. root mount).
     */
    private static final String PATCHED_PACKAGE_NAME = "dev.jz6.com.google.android.inputmethod.latin";

    private ResourceIds() {}

    /**
     * The id of {@code type/name}, or 0 when this build has no such resource.
     *
     * <p>{@code getIdentifier} answers a missing name with 0. The fragment's {@code aA()} returns
     * that id and displays a blank settings screen if no XML resolves; a missing hotkey drawable
     * instead falls back to its existing/default icon. A broken Context can still throw.
     */
    public static int byName(Context context, String type, String name) {
        android.content.res.Resources resources = context.getResources();
        String runtimePackage = context.getPackageName();
        int id = resources.getIdentifier(name, type, runtimePackage);
        if (id != 0) {
            return id;
        }
        if (!STOCK_PACKAGE_NAME.equals(runtimePackage)) {
            id = resources.getIdentifier(name, type, STOCK_PACKAGE_NAME);
            if (id != 0) {
                return id;
            }
        }
        if (!PATCHED_PACKAGE_NAME.equals(runtimePackage)) {
            return resources.getIdentifier(name, type, PATCHED_PACKAGE_NAME);
        }
        return 0;
    }
}
