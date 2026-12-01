package dev.jz6.flexboard.extension.flags;

import java.util.Collections;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Runtime registry of Phenotype flag names locked by Flexboard patches.
 *
 * <p>Patched flag defaults only rewrite the {@code DEFAULT} layer in {@code Lodo;}. When Gboard's
 * Phenotype client syncs or {@code FlagPersistModuleProvider} reloads {@code flag_value}, higher
 * priority layers override {@code DEFAULT} unless those writes are refused for locked flags.
 *
 * <p>Populated from {@code Lodo;-><clinit>()V} and checked at the top of {@code Lodo;->q(...)Z} so
 * every non-{@code DEFAULT} write to a locked flag returns {@code false}.
 */
public final class LockedFlags {

    private static final Set<String> LOCKED =
        Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());

    private LockedFlags() {}

    /** Registers {@code flagName} so non-default flag layers cannot overwrite it. */
    public static void lock(String flagName) {
        if (flagName != null && !flagName.isEmpty()) {
            LOCKED.add(flagName);
        }
    }

    /** Returns {@code true} when {@code flagName} is locked against non-default layer writes. */
    public static boolean isLocked(String flagName) {
        return flagName != null && LOCKED.contains(flagName);
    }

    /** Clears all locked flag names; intended solely for desktop JVM tests. */
    public static void clearForTesting() {
        LOCKED.clear();
    }
}
