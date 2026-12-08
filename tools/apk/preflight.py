"""Check every patch-time assertion against a Gboard dex, before anything reaches a device.

## Why this exists

Nothing in the pipeline applies the bundle to an APK. CI compiles Kotlin; the patches themselves
only ever run inside Morphe, on the user's phone. So between "it compiles" and "it works" there is
no step at all, and the two releases that got that wrong both reached a device before anything
noticed: `0.0.1-dev.1` emitted an instruction that failed ART's verifier, and `0.0.2-dev.1` looked
up a field on the wrong class and refused to apply.

This closes that gap for the cheap half of the problem. Each check below mirrors one
`check(...)`/`error(...)` in the Kotlin, evaluated against the real dex. It cannot prove a patch
*works* — only Morphe applying it and a device running it can do that — but it catches every
binding that has moved, which is what a Gboard version bump actually breaks.

## Use

    python3 -c "
    import zipfile
    z = zipfile.ZipFile('gboard.apk')
    for n in z.namelist():
        if n.endswith('.dex'):
            z.extract(n, '/tmp/gb')
    "
    python3 tools/apk/preflight.py /tmp/gb

Exits non-zero if anything fails, so it can gate a bump.

## Updating it for a new Gboard

Edit `BINDINGS` and the register counts in `EXPECTED`. Everything else is structural and should
carry over untouched — if a *check* needs rewriting rather than a constant, that is the signal that
a patch needs rewriting too.
"""
import ast
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dexlib
import dalvik_dis as ddis
import verify  # switch and try-handler edges, for liveness in methods that have them
from dexlib import uleb

# --------------------------------------------------------------------------- what to expect

# Stable names. Gboard attaches motion event handlers and IMEs by class-name string, so R8 keeps
# these; everything in BINDINGS is obfuscated and moves on every build.
SCRUB = ('Lcom/google/android/libraries/inputmethod/motioneventhandler/scrubmove/'
         'ScrubMotionEventHandler;')
SCRUB_DELETE = ('Lcom/google/android/libraries/inputmethod/motioneventhandler/scrubmove/'
                'ScrubDeleteMotionEventHandler;')
ABSTRACT_HANDLER = ('Lcom/google/android/libraries/inputmethod/motioneventhandler/'
                    'AbstractMotionEventHandler;')
KEYBOARD_VIEW = 'Lcom/google/android/libraries/inputmethod/widgets/SoftKeyboardView;'
LATIN_IME = 'Lcom/google/android/apps/inputmethod/libs/latin5/LatinIme;'
ABSTRACT_IME = 'Lcom/google/android/libraries/inputmethod/ime/AbstractIme;'
LATIN_APP = 'Lmxa;'
PIXEL_BUNDLE_RECEIVER = 'Lcom/google/android/libraries/inputmethod/pixelbundle/PixelBundleBroadcastReceiver;'
ACCESS_POINTS_BAR = ('Lcom/google/android/libraries/inputmethod/accesspoint/widget/'
                     'AccessPointsBar;')
CONTEXT = 'Landroid/content/Context;'

# A `35c` invoke encodes each register in a nibble, so it can only reach v0..v15.
PACKED_INVOKE_REGISTER_LIMIT = 16

# `AbstractIme->…(L…;ZZ)V` — the shape of the undo re-commit, whatever it is called this build.
RECOMMIT_RE = re.compile(
    r'^Lcom/google/android/libraries/inputmethod/ime/AbstractIme;->\w+\((L[\w/$;]+;)ZZ\)V$')

# Gboard 18.6.3.1002251336-release-arm64-v8a.
BINDINGS = {
    'store': 'Lqpn;',
    'config': 'Lqcu;',
    'delegate': 'Lqcq;',
    'event': 'Loak;',
    'scrub_state': 'Loto;',
    'undo_slot': 'Loso;',
    'committable': 'Loqn;',
    'sigcheck': 'Lrzu;',
    'sigcheck_runner': 'Lme;',
    'toolbar_module': 'Lmpw;',
    'bar_controller': 'Lmpq;',
    'toolbar_module_base': 'Loaw;',
    # The factory every boolean Phenotype flag is built through. Hidden Features finds each
    # flag's holder class by carrying the flag's name string rather than naming the class, so the
    # holders need no bindings -- Ljpf; had one and no longer does. Names move every build; the
    # strings inside are what R8 cannot move.
    # holds the stock defaults, and the runtime flag implementation + layer enum that FlagLocking
    # hooks to prevent Phenotype sync / flag_value reloads from overriding patched flags.
    'flag_store': 'Lodl;',
    'flag_impl': 'Lodo;',
    'flag_layer': 'Loet;',
    # Letters that used to sit inline in the check bodies below, where the module docstring's
    # "edit BINDINGS and the register counts; everything else is structural and should carry
    # over untouched" was a promise this file did not keep. They fail loudly rather than
    # silently, but a maintainer following the documented bump procedure would not have touched
    # any of them.
    'start_key_holder': 'Lpva;',          # holds the start keycode the scrub engine compares
    'key_selector': 'Lpuc;',              # the sget-object the start-key read goes through
    'key_data': 'Lpva;',                  # key data; the scrub engine calls the same class start_key_holder
    'key_data_arg': 'Lpuz;',              # its second ctor argument, passed null here
    'ime_event': 'Loak;',                 # the IME event wrapper a key-data becomes
    'flag_box': 'Lodi;',                  # boxed phenotype flag read by the scrub gate
    'access_point_map': 'Lazo;',          # the map the toolbar register call writes into
    'immutable_set': 'Lwim;',             # the allowed-set the order helper stores
    'ime_base': 'Lad;',                   # expected in the settings-fragment superclass chain
    'fragment_host': 'Lbav;',             # declares the z( TypedArray resource-id helper
    'fragment_args': 'Lcej;',             # e(Bundle)V, the argument sink for the hosted screen
    'emoji_picker_options_builder': 'Lnxm;',  # builder passed supported-emoji filter in Browse D()
}

EXPECTED = {
    'dispatcher_name': 'p',              # LatinIme's event dispatcher
    'dispatcher_registers': 36,
    'suppressed_field': 'b',             # Loto;->b:Z suppression flag
    'store_singleton': 'I',              # Lqpn;->I(Context)Lqpn;
    'handler_context_field': 'o',
    'undo_slot_field': 'd',
    'recommit': 'Lcom/google/android/libraries/inputmethod/ime/AbstractIme;->u(Loqn;ZZ)V',
    'recommit_window': 40,
    'slot_field': 'Lcom/google/android/apps/inputmethod/libs/latin5/LatinIme;->d:Loso;',
    'slot_available': 'Loso;->d()Z',
    'slot_clear': 'Loso;->c()V',
    'get_int': 'Lqpn;->b(Ljava/lang/String;I)I',
    # Toolbar capacity. Both immediates the Bigger Toolbar patch rewrites, pinned at their stock
    # values: if either has moved, the patch would either raise nothing or discard a capacity
    # Gboard now ships of its own.
    # Hidden Features: the flags whose compiled-in default a patch flips. Pinned by name
    # and by shape, because forceFlagsOn refuses a flag whose default is shared with others in the
    # same <clinit> -- so a Gboard build that hoists one of these would fail at patch time with no
    # warning here otherwise.
    'hidden_feature_flags': [
        'enable_grammar_checker',
    ],
    # Flags whose default is hoisted: Gboard loads one zero and feeds it to several flags in the
    # same <clinit>, so no constant belongs to this flag alone. Hidden Features handles these with
    # the isolating emission -- a constant scoped to the flag's own call -- and these pins assert
    # the shape that makes that necessary and safe. Each entry is (flag, register sharer).
    'hidden_feature_flags_shared': [
        ('enable_close_proactive_suggestions_access_point', 'enable_auto_fill_pk_fallback_ui'),
    ],
    'toolbar_capacity_flag': 'config_max_access_points',
    'toolbar_stock_flag_default': -1,
    'toolbar_stock_ceiling': 8,
    'scrub_g_registers': 13,
    'scrub_r_registers': 13,
    'engine_ctor_registers': 10,
    'apply_preferences_registers': 2,
    'apply_preferences_ins': 2,
    # Gboard preference ids and the keys they name. A key *is* the string resource's value --
    # `Lqpn;` resolves an id through PreferenceKeyCache, which is Resources.getString behind a
    # cache -- so the extension writes these by calling getString(id) itself.
    #
    # These were pinned in Kotlin for several releases with nothing checking them: a renumbering
    # would have silently written a preference nobody meant, and the swipe gesture would have
    # stopped attaching with no diagnostic anywhere.
    'gboard_preference_keys': [
        (0x7f140951, 'enable_scrub_delete'),
        (0x7f140935, 'enable_gesture_input'),
        (0x7f140931, 'pref_enable_flick_symbols'),
        # Used once to clean up the obsolete "0.6" value left by older Flexboard builds.
        (0x7f1409e6, 'keyboard_slide_sensitivity_ratio'),
        (0x7f140953, 'enable_secondary_digits'),
        (0x7f1408eb, 'block_offensive_words'),
        (0x7f140a77, 'show_suggestions'),
        (0x7f140a76, 'show_suggestion_strip'),
        (0x7f140937, 'pref_key_enable_grammar_checker'),
        (0x7f14095a, 'enable_smart_reply'),
    ],
    'sigcheck_runner_registers': 15,
    'undo_scratch': [4, 5, 6],
    'clamp_scratch': [5, 7, 9],
    'stock_start_keycode': 67,
    # ---- the native-registration path in ToolbarButtonsPatch
    #
    # The bar-controller's constructor is the hook site, so its register count is pinned. A bump
    # moves it and the insertion would write past the locals, which is invisible until the phone
    # verifies. Currently 13 on Gboard 18.0.3.
    'native_controller_init_registers': 11,
    # The ARSC string-array listing what the toolbar accepts. The id has to be in this array or
    # the read filter drops the persisted order's mention of the button, which is the whole point
    # of native registration.
    'native_allowed_array': 0x7f0300d9,
    # The widening feature (docs/toolbar-access-points.md) splices flexboard_* ids into this
    # array in res/values — its size is the cheap whole-content canary, and the <init> that
    # reads it exactly once into the allowed-id set is the dex seam the splice relies on.
    'native_allowed_array_size': 44,
    # Lmku.<init>: getResources().getStringArray(id) -> Lvxe.o(array) -> iput allowed set.
    # The 43-entry array's one construction site; a bump that moves the read elsewhere or reads
    # it twice changes the fold/filter semantics the widening design depends on.
    'order_helper_init': 'Lmpb;-><init>(Landroid/content/Context;Lnbt;)V',
    'order_helper_init_registers': 9,
    # The per-open refresh seam: the toolbar module's start-input method (fn — its obfuscated
    # name is R8-moved every build; the descriptor is what it anchors on), its register count,
    # and the tail return placement the refresh insertion depends on.
    'toolbar_refresh_method':
        'Lmpw;->fw(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z',
    'toolbar_refresh_registers': 8,
    # The hotkey default icons live by name now: the picker grid is the Flexboard vector pack
    # through getIdentifier, so the id table this used to pin has no consumer left and its
    # false alarms on a renumbering would guard nothing.
    # ---- text editing buttons
    # The three resource ids Gboard's text-editing access-point seed uses together. The patch finds
    # the seed by them and then reads the builder's setters out of it by the value each is handed,
    # because five setters share the signature (I)V and naming one would be a bet on R8's letters.
    'buttons_seed_literals': [0x7f08052e, 0x7f14068e, 0x7f14110a],
    # Every button's label and icon, with the path signature the icon was found by. The labels are
    # Gboard's own strings, already translated; the icons are Material's, which Gboard bundles and
    # never draws -- its text editing panel spells all three out in words with no icon at all.
    # Neither has a dex anchor, so both need the resource table. Found with tools/apk/glyphs.py.
    'buttons_resources': [
        ('Select all', 0x7f1404fb, 0x7f080202, 'M9,9h6v6L9,15L9,9z'),
        ('Copy', 0x7f1404e5, 0x7f0801fe, 'M19,21L8,21L8,7h11v14z'),
        ('Paste', 0x7f1404f5, 0x7f080201, 'M19,20L5,20L5,4h2v3h10L17,4h2v16z'),
    ],
    # The generated builder's own words for the properties it refuses to build without. These are
    # string literals in the dex, which is why they are worth anchoring on: R8 renames the class,
    # the methods and the fields around them and leaves these untouched.
    'hotkey_properties': [' icon', ' label', ' contentDescription'],
    # Of those, the ones whose literal is a String and so can be written directly. The icon's
    # literal is an Icon, which is why it is not here.
    'hotkey_literal_properties': [' label'],
    # Toolbar ids Flexboard's native-registered buttons borrow from the allowed-set array. They
    # have to be in the array (else the read filter drops them) AND dormant in dex (else our
    # definition would clobber a real Gboard AP with the same id). One entry per registered
    # button, so a future bump that adds a real handler for one is caught here before it ships.
    # The ids ToolbarButtonsPatch registers. These are Flexboard's own now, admitted into the
    # allowed-set array by toolbarIdAdmissionPatch, so unlike the dormant Gboard ids they replaced they
    # are deliberately NOT in the stock array this file reads -- only the dormancy check below
    # applies to them.
    'native_button_ids': [
        'flexboard_select_all',
        'flexboard_copy',
        'flexboard_paste',
    ],
    # The stock id toolbarIdAdmissionPatch locates the allowed-set array by. Nothing registers against
    # it; it just has to still be in the array, because the array's own name is obfuscated per
    # build and its contents are the only stable way to find it.
    'native_allowed_set_sentinel': 'editor_info',
    'buttons_oncreate_registers': 12,
    # The keycode Gboard wraps a Runnable in, and the dispatcher that runs it. Two other classes
    # test this keycode and decline it, so "something tests it" is not the check that matters.
    'buttons_runnable_keycode': -40007,
    # ---- the native settings screen
    # Unobfuscated names — Gboard's preference XML addresses both by class-name string, so R8 can
    # never move them. The attrs are read by literal name off NullNamespace; rename-safe the same
    # way, which is what makes them pinnable at all.
    'native_settings_host_fragment':
        'Lcom/google/android/libraries/inputmethod/preferencewidgets/CommonPreferenceFragment;',
    'native_settings_slider':
        'Lcom/google/android/libraries/inputmethod/preferencewidgets/InlineSliderPreference;',
    'native_settings_slider_attrs': [
        'slider_min_value', 'slider_max_value', 'slider_scale',
        'slider_unit', 'slider_text_left', 'slider_text_right',
    ],
    # The click dispatch the extension's settings fragment overrides (the ported
    # onPreferenceTreeClick) and the preference manager it is reached through. Obfuscated
    # letters, moved by R8 every build — run() pins the *shapes* behind them, which is what
    # tells "renamed" apart from "removed" on a bump.
    'native_settings_tree_listener': 'Lceo;',
    'native_settings_manager': 'Lcet;',
    # ---- vibration: two constant-return patches on obfuscated methods
    # The mode method the settings fragment and the key-release dispatch both call, and the
    # suppression gate on the vibrator path. Both are obfuscated; both pinned to this build.
    'vibration_mode_class': 'Lpoi;',
    'vibration_mode_method': 'b',
    'vibration_mode_registers': 7,
    'browse_display_registers': 30,
    'browse_scratch_register': 5,
    # ---- phenotype flag locking
    'flag_impl_clinit_registers': 1,
    'flag_impl_set_registers': 4,
    'flag_impl_set_ins': 3,
    'flag_impl_set_default_registers': 8,
    'flag_impl_set_default_ins': 3,
    'flag_impl_set_default_tries': 2,
    'locked_stock_true_flags': [
        'config_agentic_dictation',
        'config_proofread',
        'config_translate',
        'enable_jetson_in_toolbar',
        'filter_rambler_contributed_input_view_session',
        'nga_enable_undo_delete',
    ],
    # Lpoj;->n()Z was pinned here while the patch overwrote it. It does not any more -- the
    # method is isVibrationEnabled, not a suppression gate, and blanking it turned the vibrator
    # off. Nothing reads these now, and a pin in front of no edit can only fail a build that
    # would have been fine.
    'pixel_bundle_on_receive_registers': 10,
    'pixel_bundle_min_sdk': 36,
    'custom_sticker_corpus_registers': 10,
    'custom_sticker_corpus_tries': 1,
    'custom_sticker_available_status': 3,
    'custom_sticker_module_def_registers': 11,
    'speech_enhancement_eval_registers': 7,
    'smart_dictation_flags': (
        'enable_nga',
        'enable_advanced_features_in_consolidated_sd_stack',
        'enable_s3_as_fallback_in_smart_dictation',
        'disable_advanced_features_in_smart_dictation',
        'support_sd_on_all_imes',
        'enable_speech_enhancement_for_multilang_users',
    ),
    'writing_tools_isolated_flags': (
        'writing_helper',
        'writing_tools',
        'writing_tools_enable_stable_entrance',
        'enable_writing_tools_for_minors',
        'enable_writing_tools_v2_on_toolbar',
    ),
    'writing_tools_release_off_flags': (
        'enable_writing_tools_v2',
    ),
    'writing_tools_locked_stock_false_flags': (
        'writing_tools_v2_enable_prompt_download',
        'writing_tools_enable_hybrid',
        'writing_tools_v2_enable_multi_role_prompt',
        'writing_tools_v2_enable_screenshot_context',
    ),
}

# --------------------------------------------------------------------------- dex helpers
# dexlib deliberately exposes only what its own scans need; these add the two reads this wants.


def class_defs(d):
    import struct
    for i in range(d.cls_n):
        ci, af, su, io, sf, ao, cd, sv = struct.unpack_from('<8I', d.b, d.cls_o + 32 * i)
        yield d.type(ci), (d.type(su) if su != 0xFFFFFFFF else None), cd


def find_class(dl, name):
    for d in dl:
        for cname, sup, cd in class_defs(d):
            if cname == name:
                return d, sup, cd
    return None, None, None


def class_access_flags(dl, name):
    """The class_def_item's access flags, or None when the class is absent."""
    import struct
    for d in dl:
        for i in range(d.cls_n):
            ci, af, _su, _io, _sf, _ao, _cd, _sv = struct.unpack_from(
                '<8I', d.b, d.cls_o + 32 * i)
            if d.type(ci) == name:
                return af
    return None


def literal_of(a):
    """The `#N` an instruction carries, or None.

    Read off the operand rather than the mnemonic: dis.py prints the arithmetic opcodes as family
    placeholders. Hex as well as decimal, because `const` and `const/high16` render in hex and a
    decimal-only pattern silently matches the leading zero of `#0x5`.
    """
    m = re.search(r'#(-?0x[0-9a-fA-F]+|-?\d+)', a or '')
    return int(m.group(1), 0) if m else None


def flag_layout(ins, flag):
    """How a boolean Phenotype flag takes its default, as `flipFlagDefault` decides it.

    Returns None when the flag is not declared here, otherwise a dict of:

      own       -- it writes its own constant between its name and its factory call
      effective -- the value that constant actually holds, wherever it was written
      shared    -- another flag reads the same register afterwards without rewriting it
      isolate   -- forcing this flag on requires the isolating emission

    This is the rule three device failures came from getting wrong, in three different ways:
    reading "hoisted" as "off", leaving the effective value unresolved, and assuming a flag that
    owns its constant cannot be sharing it. Owning the constant written *before* you says nothing
    about who reads it *next*, so both directions are here and `isolate` is the disjunction.
    """
    idx = next((i for i, (_pc, n_, a_) in enumerate(ins)
                if n_.startswith('const-string') and f"'{flag}'" in (a_ or '')), None)
    if idx is None:
        return None
    factory = f"{BINDINGS['flag_store']}->a(Ljava/lang/String;Z)Lodi;"
    name_register = regs(ins[idx][2])[:1]
    call = next((j for j in range(idx + 1, min(idx + 6, len(ins)))
                 if ins[j][1].startswith('invoke-static') and
                 (ins[j][2] or '').endswith(factory) and
                 invoke_regs(ins[j][2])[:1] == name_register and
                 not any(ins[k][1].startswith('const-string') for k in range(idx + 1, j))), None)
    if call is None:
        return None
    reg = invoke_regs(ins[call][2])[1]

    def writes(j):
        n, a = ins[j][1:]
        operands = regs(a)
        _extra_sources, wide_dest = wide_pairs(n, operands)
        return (not n.startswith(READS_FIRST_OPERAND) and operands[:1] == [reg]) or reg in wide_dest

    own = [j for j in range(idx + 1, call) if writes(j)]
    src = own[-1] if own else next((j for j in range(idx - 1, -1, -1) if writes(j)), None)

    nxt = next((j for j in range(call + 1, len(ins)) if writes(j)), len(ins))
    later = [j for j in range(call + 1, nxt)
             if reg in (invoke_regs(ins[j][2] or '') if ins[j][1].startswith('invoke')
                        else regs(ins[j][2] or '') if ins[j][1].startswith(READS_FIRST_OPERAND)
                        else regs(ins[j][2] or '')[1:])]

    return {
        'own': bool(own),
        'effective': (literal_of(ins[src][2]) if src is not None and
                      ins[src][1].startswith('const') and
                      not ins[src][1].startswith('const-wide') else None),
        'shared': bool(later),
        'isolate': bool(later) or not own,
        'register': reg,
    }


def string_of(a):
    """The Python str carried by a `const-string` operand text, or None."""
    if not a or ',' not in a:
        return None
    lit = a.split(',', 1)[1].strip()
    try:
        val = ast.literal_eval(lit)
    except (SyntaxError, ValueError):
        return None
    return val if isinstance(val, str) else None


def string_flag_layout(ins, flag):
    """How a String Phenotype flag takes its default, mirroring `rewriteStringFlagDefault`."""
    idx = next((i for i, (_pc, n_, a_) in enumerate(ins)
                if n_.startswith('const-string') and string_of(a_) == flag), None)
    if idx is None:
        return None
    flag_store = BINDINGS['flag_store']
    factory = f'{flag_store}->e(Ljava/lang/String;Ljava/lang/String;)Lodi;'
    name_register = regs(ins[idx][2])[:1]
    if not name_register:
        return None

    def writes(j):
        n, a = ins[j][1:]
        operands = regs(a)
        _extra_sources, wide_dest = wide_pairs(n, operands)
        return (not n.startswith(READS_FIRST_OPERAND) and operands[:1] == [reg]) or reg in wide_dest

    call = None
    for j in range(idx + 1, min(idx + 6, len(ins))):
        n_, a_ = ins[j][1], ins[j][2] or ''
        if (n_.startswith('invoke-static') and a_.endswith(factory)
                and invoke_regs(a_)[:1] == name_register):
            call = j
            break
        operands = regs(a_)
        _extra_sources, wide_dest = wide_pairs(n_, operands)
        if (not n_.startswith(READS_FIRST_OPERAND) and operands[:1] == name_register) or name_register[0] in wide_dest:
            break
        if f'{flag_store}->' in a_ and n_.startswith('invoke'):
            break
    if call is None:
        return None

    reg = invoke_regs(ins[call][2])[1]
    own = [j for j in range(idx + 1, call) if writes(j)]
    src = own[-1] if own else next((j for j in range(idx - 1, -1, -1) if writes(j)), None)
    nxt = next((j for j in range(call + 1, len(ins)) if writes(j)), len(ins))
    later = [j for j in range(call + 1, nxt)
             if reg in (invoke_regs(ins[j][2] or '') if ins[j][1].startswith('invoke')
                        else regs(ins[j][2] or '') if ins[j][1].startswith(READS_FIRST_OPERAND)
                        else regs(ins[j][2] or '')[1:])]

    return {
        'own': bool(own),
        'effective': (string_of(ins[src][2])
                      if src is not None and ins[src][1].startswith('const-string') else None),
        'shared': bool(later),
        'isolate': bool(later) or not own,
        'register': reg,
    }


def declared_flag_calls(source):
    """Each forced/isolation set in the source, one per forceFlagsOn call."""
    source = re.sub(r'//[^\n]*', '', source)
    out = []
    for call in re.finditer(r'forceFlagsOn\((.*?)\n\s*\)\n', source, re.S):
        positional, _, isolating = call.group(1).partition('isolating')
        out.append((set(re.findall(r'"([a-z0-9_]+)"', positional)),
                    set(re.findall(r'"([a-z0-9_]+)"', isolating))))
    return out


def declared_flag_sets(source):
    """The flags a one-call patch forces and the subset it isolates, read from source.

    Parsed rather than restated, so the pin compares the patch against the APK instead of comparing
    two copies of the same assumption.
    """
    calls = declared_flag_calls(source)
    return calls[0] if len(calls) == 1 else (None, None)


def declared_string_flag_calls(source):
    """Each {flag: target}/isolation pair in the source, one per forceStringFlags call."""
    source = re.sub(r'//[^\n]*', '', source)
    out = []
    for call in re.finditer(r'forceStringFlags\((.*?)\n\s*\)\n', source, re.S):
        positional, _, isolating = call.group(1).partition('isolating')
        mapping = dict(re.findall(r'"([a-z0-9_]+)"\s+to\s+"([^"]*)"', positional))
        iso = set(re.findall(r'"([a-z0-9_]+)"', isolating))
        out.append((mapping, iso))
    return out


def declared_string_flag_sets(source):
    """The string flags a one-call patch forces and the subset it isolates, read from source."""
    calls = declared_string_flag_calls(source)
    return calls[0] if len(calls) == 1 else (None, None)


def find_string_holder(dl, needle):
    """The class whose `<clinit>` loads [needle] as a string literal, or None.

    Flags are declared in R8-generated holder classes whose names move between builds, so they are
    located by the one thing that does not move -- the flag name itself.
    """
    for d in dl:
        for cname, _af, cd in d.classes():
            for m, _maf, co in d.class_methods(cd):
                if not co or not m.endswith('-><clinit>()V'):
                    continue
                # ddis, not a bare `disasm`. The first version of this named the wrong module and
                # the except below swallowed the NameError, so the helper returned None for every
                # flag and six pins failed with no hint why.
                code = d.code(co)
                if code is None:
                    continue
                ins = ddis.disasm(d, code)
                for _pc, n_, a_ in ins:
                    if n_.startswith('const-string') and f"'{needle}'" in (a_ or ''):
                        return cname
    return None


def class_interfaces(dl, name):
    """Every interface a class declares, or None when the class is absent.

    `implements` is not decoration when a patch emits a `check-cast`: casting a field typed as the
    interface down to the implementation is only sound while the implementation still implements it.
    dexlib's `classes()` discards `interfaces_off`, so read the class_def_item directly.
    """
    import struct
    for d in dl:
        for i in range(d.cls_n):
            ci, _af, _su, io, _sf, _ao, _cd, _sv = struct.unpack_from(
                '<8I', d.b, d.cls_o + 32 * i)
            if d.type(ci) != name:
                continue
            if not io:
                return []
            size = struct.unpack_from('<I', d.b, io)[0]
            return [d.type(struct.unpack_from('<H', d.b, io + 4 + 2 * k)[0])
                    for k in range(size)]
    return None


def method_access_flags(dl, descriptor):
    """A method's access flags, or None when it is absent.

    Existence is not the property an emitter depends on. `invoke-static` against a method that
    stopped being static, or `invoke-interface` against a class, assembles cleanly and fails
    verification on the device -- where this project cannot read the error.
    """
    for d in dl:
        for cname, _af, cd in d.classes():
            if not descriptor.startswith(cname + '->'):
                continue
            for m, maf, _co in d.class_methods(cd):
                if m == descriptor:
                    return maf
    return None


def class_fields(d, cd):
    """(descriptor, is_static) for every field of a class_data_item."""
    if not cd:
        return
    b = d.b
    sf, o = uleb(b, cd)
    inf, o = uleb(b, o)
    dm, o = uleb(b, o)
    vm, o = uleb(b, o)
    for count, static in ((sf, True), (inf, False)):
        idx = 0
        for _ in range(count):
            diff, o = uleb(b, o)
            af, o = uleb(b, o)
            idx += diff
            yield d.field(idx), static


def field_access_flags(dl, descriptor):
    """The encoded_field access bits for a concrete descriptor (not just its existence)."""
    owner = descriptor.split('->')[0]
    d, _sup, cd = find_class(dl, owner)
    if d is None or not cd:
        return None
    b = d.b
    sf, o = uleb(b, cd)
    inf, o = uleb(b, o)
    _dm, o = uleb(b, o)
    _vm, o = uleb(b, o)
    for count in (sf, inf):
        idx = 0
        for _ in range(count):
            diff, o = uleb(b, o)
            flags, o = uleb(b, o)
            idx += diff
            if d.field(idx) == descriptor:
                return flags
    return None


def superclass_chain(dl, name, limit=16):
    out, cur = [], name
    while cur and len(out) < limit:
        out.append(cur)
        if cur == 'Ljava/lang/Object;':
            break
        d, sup, cd = find_class(dl, cur)
        if d is None:
            out.append('(not in dex)')
            break
        cur = sup
    return out


def find_instance_field(dl, type_, name):
    """Resolved the way the runtime resolves a field reference — walking up until one declares it.

    `ClassDef.instanceFields` alone is not enough, which is what shipped as `0.0.2-dev.1`.
    """
    cur = type_
    while cur:
        d, sup, cd = find_class(dl, cur)
        if d is None:
            return None
        for fd, static in class_fields(d, cd):
            if not static and fd.split('->')[1].split(':')[0] == name:
                return fd
        cur = sup
    return None


def switch_keys(dex, c):
    """Every case key of every switch in a method, including the ones no literal search can find.

    A packed-switch payload stores only its *first* key and a count; the rest are implied by
    position, so a keycode handled by one appears nowhere as a `const` and a literal search
    reports it unhandled. That is not a hypothetical -- it is how -10086 was first, wrongly,
    concluded to be handled, and how the -40007 dispatcher was first, wrongly, concluded absent.
    """
    b, keys = dex.b, set()
    base = c['insns_off']
    end = base + 2 * c['insns_size']
    p = base
    while p < end:
        unit = struct.unpack_from('<H', b, p)[0]
        op = unit & 0xff
        if op == 0x00 and unit >> 8:
            ident = unit >> 8
            if ident == 1:                                     # packed-switch payload
                size = struct.unpack_from('<H', b, p + 2)[0]
                first = struct.unpack_from('<i', b, p + 4)[0]
                keys.update(range(first, first + size))
                n = size * 2 + 4
            elif ident == 2:                                   # sparse-switch payload
                size = struct.unpack_from('<H', b, p + 2)[0]
                keys.update(struct.unpack_from(f'<{size}i', b, p + 4))
                n = size * 4 + 2
            else:                                              # fill-array-data
                width = struct.unpack_from('<H', b, p + 2)[0]
                size = struct.unpack_from('<I', b, p + 4)[0]
                n = (size * width + 1) // 2 + 4
            p += 2 * n
            continue
        p += 2 * dexlib._L[op]
    return keys


def body(dl, descriptor):
    d, c, maf = ddis.find(descriptor, dl)
    if not c:
        return None, None
    return c, ddis.disasm(d, c)


def regs(arg):
    """The registers an operand text names, and nothing else.

    Scanning the whole string for `v\\d+` also matches inside descriptors and literals, which this
    dex is full of: `check-cast v3, Landroid/support/v7/widget/AppCompatTextView;` yielded [3, 7],
    `const-string v0, 'SSLv3'` yielded [0, 3]. 1,671 method descriptors here contain that shape.
    Phantoms entered `live_free` as sources and inflated liveness, so the anti-vacuity
    counter-checks that assert a register is *not* live could pass for the wrong reason.

    Registers only ever appear before the reference, so the descriptor is cut away first: an
    invoke's braces close before its target, and everything else separates them with `, L` or
    `, [`. Nothing currently analysed contains a phantom, so this changes no result today.
    """
    head = arg
    if '}' in head:
        head = head.split('}', 1)[0]
    else:
        head = re.split(r",\s*(?=[L\[])|,\s*(?=')", head)[0]
    return [int(x) for x in re.findall(r'v(\d+)', head)]


def invoke_regs(arg):
    """An invoke's register list, expanding `/range`'s `{vA .. vB}` form, which `regs` would
    otherwise read as just its two endpoints."""
    m = re.search(r'\{v(\d+) \.\. v(\d+)\}', arg)
    if m:
        return list(range(int(m.group(1)), int(m.group(2)) + 1))
    return regs(arg)


# Mnemonics whose first register operand is a *source*, not a destination. Everything else that
# names a register writes the first one, which is what makes `writes_before` usable as a liveness
# test rather than a guess.
#
# `check-cast` belongs here and was missing. It reads its register, verifies the type and leaves the
# value in place -- it writes nothing. Treating it as a write let liveness *discard* the register,
# which under-approximates liveness and so over-reports deadness: the one direction that hands an
# emitter a register still carrying a live value. `Lpvf;->t` alone has three of them on registers
# this project uses as scratch.
READS_FIRST_OPERAND = ('if-', 'invoke', 'iput', 'sput', 'aput', 'return', 'throw', 'monitor',
                       'fill-array', 'packed-switch', 'sparse-switch', 'check-cast')

# Mnemonics whose first register operand is *both* source and destination: `add-int/2addr v0, v1`
# is `v0 += v1`. Killing v0 without first counting it as a read loses the liveness of every value
# feeding an accumulator. dis.py prints these as family placeholders (`binop2addr...`), so match on
# the substring rather than on any one mnemonic.
READS_AND_WRITES_FIRST_OPERAND = ('2addr',)

# `filled-new-array` reads every register it names and writes none -- its result goes to a following
# `move-result-object`. It is not caught by the 'fill-array' prefix above, which matches only
# `fill-array-data`, so it was being treated as a write and killing its own first argument.
READS_FIRST_OPERAND = READS_FIRST_OPERAND + ('filled-new-array',)

# ---- 64-bit operands -------------------------------------------------------------------------
#
# A wide value occupies a register *pair*, r and r+1. Modelling only r loses half of every long and
# double: `move-result-wide v5` silently clobbers v6, and `cmp-long v11, v4, v11` silently reads v5
# and v12. Both directions of that error report a register as free when it is not.
#
# dis.py renders arithmetic as opcode-hex families (`binop9b`, `unop81`) rather than mnemonics, so
# these are decoded from the opcode byte, which is exact. Everything else is named.
WIDE_DEST_NAMES = ('const-wide', 'move-wide', 'move-result-wide', 'iget-wide', 'sget-wide',
                   'aget-wide')
WIDE_SRC_NAMES = ('move-wide', 'iput-wide', 'sput-wide', 'aput-wide', 'return-wide', 'cmp-long',
                  'cmpg-double', 'cmpl-double')
# neg-long, not-long, neg-double, int-to-long, int-to-double, long-to-double, float-to-long,
# float-to-double, double-to-long. 0x89 was missed on the first pass and the omission was
# caught by a real pin: the scrub clamp inserts at a `float-to-double`, which writes the very
# pair the emission borrows, so leaving it out reported its high half live on entry.
_UNOP_WIDE_DEST = {0x7d, 0x7e, 0x80, 0x81, 0x83, 0x86, 0x88, 0x89, 0x8b}
_UNOP_WIDE_SRC = {0x7d, 0x7e, 0x80, 0x84, 0x85, 0x86, 0x8a, 0x8b, 0x8c}
# long: 0x9b-0xa5 and 0xbb-0xc5.  double: 0xab-0xaf and 0xcb-0xcf.
_BINOP_WIDE = set(range(0x9b, 0xa6)) | set(range(0xab, 0xb0))
_BINOP2_WIDE = set(range(0xbb, 0xc6)) | set(range(0xcb, 0xd0))
# shl/shr/ushr-long take a *narrow* second operand, so their last source is not a pair.
_SHIFT_LONG = {0xa3, 0xa4, 0xa5, 0xc3, 0xc4, 0xc5}


def _family_opcode(mnemonic):
    """The opcode byte behind a `binop9b`/`unop81`-style family placeholder, or None."""
    for prefix in ('binop2addr', 'binop', 'unop'):
        if mnemonic.startswith(prefix):
            try:
                return int(mnemonic[len(prefix):], 16)
            except ValueError:
                return None
    return None


def wide_pairs(mnemonic, registers):
    """(extra_sources, extra_destinations) contributed by 64-bit operands.

    Returns the *second* word of every register pair the instruction touches, so a caller can add
    them to what `regs`/`invoke_regs` already found. Sources and destinations are separated because
    over-reporting a source is conservative and over-reporting a destination is not.
    """
    if not registers:
        return [], []
    op = _family_opcode(mnemonic)
    if op is not None:
        if op in _UNOP_WIDE_DEST or op in _UNOP_WIDE_SRC:
            dest = [registers[0] + 1] if op in _UNOP_WIDE_DEST else []
            src = [registers[1] + 1] if op in _UNOP_WIDE_SRC and len(registers) > 1 else []
            return src, dest
        if op in _BINOP_WIDE or op in _BINOP2_WIDE:
            sources = registers[1:] if op in _BINOP_WIDE else registers
            if op in _SHIFT_LONG and sources:
                sources = sources[:-1]
            return [r + 1 for r in sources], [registers[0] + 1]
        return [], []
    dest = [registers[0] + 1] if mnemonic.startswith(WIDE_DEST_NAMES) else []
    if mnemonic.startswith(WIDE_SRC_NAMES):
        # `move-wide vA, vB` writes the A pair and reads the B pair. `cmp-long`/`cmp?-double` write
        # a *narrow* int into vA and read two pairs. The stores read every operand they name.
        if mnemonic.startswith(('move-wide', 'cmp-long', 'cmpg-double', 'cmpl-double')):
            sources = registers[1:]
        else:
            sources = registers
        return [r + 1 for r in sources], dest
    return [], dest


def writes_before(ins, reg, after_pc, before_pc):
    """Instructions in (after_pc, before_pc] that overwrite vreg."""
    return [(pc, n) for pc, n, a in ins
            if after_pc < pc <= before_pc
            and not n.startswith(READS_FIRST_OPERAND)
            and regs(a)[:1] == [reg]]


def live_free(ins, register_count, at_pc, switch_targets=None, exception_targets=None):
    """Registers that are dead at `at_pc`, by backward liveness over the real control flow.

    A forward "is the next touch a write?" scan is not sound here and gets a real answer wrong:
    in `r()` it reports v3 free because the table walk writes it, but the `if-gt` guarding that
    walk branches straight past the write to a path that reads v3. Borrowing it would corrupt the
    extrapolated word count on long swipes, silently. So this does the fixpoint properly.

    `switch_targets` and `exception_targets` are `verify.switch_case_targets` and
    `verify.catch_targets` for the same method: instruction index -> target indices, decoded from
    the dex. Without them a switch is refused, and every instruction is edged to every handler.
    """
    n = len(ins)
    pcs = [i[0] for i in ins]
    index = {p: k for k, p in enumerate(pcs)}

    # A switch's case targets live in a payload the instruction stream does not carry, so without
    # decoded targets its edges would be missing and every register the cases read would look dead.
    # Refuse rather than answer: a wrong answer here is not visible until it is on a device.
    if switch_targets is None and any(
            mnemonic.startswith(('packed-switch', 'sparse-switch')) for _pc, mnemonic, _a in ins):
        raise ValueError('live_free cannot model a switch without its decoded case targets')

    # Without the try table: every handler entry is a `move-exception`, and an exception can be
    # raised anywhere inside the try. Edging every instruction to every handler over-approximates --
    # some of those instructions are outside any try -- which keeps registers live that might not
    # be, the safe direction. With it, only instructions that can throw inside a range are edged.
    handlers = [k for k, (_pc, mnemonic, _a) in enumerate(ins)
                if mnemonic.startswith('move-exception')]

    def successors(k):
        _, mnemonic, args = ins[k]
        match = re.search(r'-> (\d+)', args)
        # Only a branch's operand is a target. `fill-array-data` also carries `-> pc`, and matching
        # it invents an edge to a payload.
        target = ([index[int(match.group(1))]]
                  if match and mnemonic.startswith(('goto', 'if-')) else [])
        if mnemonic.startswith('goto'):
            out = target
        elif mnemonic.startswith(('return', 'throw')):
            out = []
        else:
            out = target + ([k + 1] if k + 1 < n else [])
        if mnemonic in ('packed-switch', 'sparse-switch'):
            out = out + list(switch_targets[k])
        if exception_targets is not None:
            return out + list(exception_targets.get(k, ()))
        return out + handlers

    live = [set() for _ in range(n + 1)]
    for _ in range(500):
        changed = False
        for k in range(n - 1, -1, -1):
            _, mnemonic, args = ins[k]
            # invoke_regs, not regs: `{v3 .. v12}` is ten registers, and reading it as its two
            # endpoints declared v4-v11 dead at the instruction that passes them as arguments.
            r = invoke_regs(args)
            out = set()
            for t in successors(k):
                out |= live[t]
            if mnemonic.startswith(READS_FIRST_OPERAND):
                sources, destinations = r, []
            elif any(w in mnemonic for w in READS_AND_WRITES_FIRST_OPERAND):
                sources, destinations = r, ([r[0]] if r else [])
            else:
                sources, destinations = r[1:], ([r[0]] if r else [])
            wide_sources, wide_destinations = wide_pairs(mnemonic, r)
            sources = list(sources) + wide_sources
            destinations = list(destinations) + (wide_destinations if destinations else [])
            new = set(out)
            new -= set(destinations)
            new |= set(sources)
            if new != live[k]:
                live[k] = new
                changed = True
        if not changed:
            break
    at = live[index[at_pc]]
    return [r for r in range(register_count) if r not in at]


# --------------------------------------------------------------------------- checks

# The floor for the check count. Not the exact number: adding a pin should not require editing
# two places. It exists to catch a *collapse*, which is what an empty dex-derived list causes.
MINIMUM_CHECKS = 291  # 31 orphaned pins removed and six current-shape guards added.

# And the floor when an APK is supplied too, which is how the gate runs it. Two numbers because the
# resource pins only exist in that mode: a single floor either has to sit below the dex-only count,
# which leaves twenty-odd resource pins free to vanish unnoticed, or above it, which breaks the
# dex-only run. The whole point of a floor is that it sits just under the real number.
MINIMUM_CHECKS_WITH_APK = 325  # Leave room for new pins without allowing a collapsed check set.


class Report:
    def __init__(self):
        self.rows = []
        # Set once an APK is opened, which unlocks the resource pins and so a higher floor.
        self.saw_apk = False

    def __call__(self, name, ok, detail=''):
        self.rows.append((bool(ok), name, detail))
        return bool(ok)

    def skip(self, name, why):
        """A check that could not run.

        Deliberately not the same thing as a pass. A check that silently does not run is the
        failure mode this tool exists to prevent, so a skip is printed and counted apart from the
        pass total rather than being folded into it.
        """
        self.rows.append((None, name, why))
        return False

    def finish(self):
        width = max(len(n) for _, n, _ in self.rows)
        failed = skipped = 0
        for ok, name, detail in self.rows:
            if ok is None:
                skipped += 1
                state = 'SKIP'
            else:
                failed += not ok
                state = 'PASS' if ok else 'FAIL'
            shown = detail if ok is not True else ''
            print(f'{state}  {name:<{width}}  {shown}'.rstrip())
        total = len(self.rows) - skipped
        tail = f', {skipped} skipped' if skipped else ''
        print(f'\n{total - failed}/{total} passed{tail}')

        # A floor on the number of checks, because most of these rows are emitted inside `for`
        # loops over lists derived from the dex. If one of those lists comes back empty -- a
        # renamed class, a moved anchor, a regex that stopped matching -- its rows simply do not
        # appear, and the run still prints N/N passed. That is the concrete mechanism behind
        # AGENTS.md's "a pin count is a statement about Gboard, not about the build", and the only
        # defence is to notice that the count fell. Raise it when the real count rises.
        floor = MINIMUM_CHECKS_WITH_APK if self.saw_apk else MINIMUM_CHECKS
        if len(self.rows) < floor:
            print(f'\nFAIL  preflight produced {len(self.rows)} checks, fewer than the '
                  f'{floor} it is expected to run. Rows are emitted inside loops over '
                  f'dex-derived lists; a list that came back empty removes its checks silently '
                  f'and leaves the total looking clean.')
            failed += 1
        return failed


def _read_string_array(data, table, type_id, entry_index):
    """Items in the ARSC string-array at (type_id, entry_index), resolved to their values.

    `arsc.Table` deliberately skips complex (bag) entries — string arrays are bags, so the entry
    itself never lands in its `entries` map and we walk it here. All three entry-table layouts are
    supported (dense, FLAG_SPARSE, FLAG_OFFSET16), because a future aapt2 build is allowed to
    pick any of them for this array and the check should not care which.
    """
    pos = 12  # skip the ResTable header's own ResChunk_header
    _ct, _hs, cs = struct.unpack_from('<HHI', data, pos)
    pos += cs  # skip the global string pool
    pkg_pos = pos
    _ct, pkg_hsize, pkg_size = struct.unpack_from('<HHI', data, pkg_pos)
    pos = pkg_pos + pkg_hsize
    pkg_end = pkg_pos + pkg_size
    while pos < pkg_end:
        ct2, hs2, cs2 = struct.unpack_from('<HHI', data, pos)
        if ct2 == 0x0201 and data[pos + 8] == type_id:  # RES_TABLE_TYPE with our id
            flags = data[pos + 9]
            ecount, eoff = struct.unpack_from('<II', data, pos + 12)
            # `hs2` is the full header size — the ResTable_config is already inside it, so
            # adding cfg_size here would land us past the index table by exactly that much.
            idx_base = pos + hs2
            base = pos + eoff
            if flags & 0x02:  # FLAG_OFFSET16
                raw = struct.unpack_from(f'<{ecount}H', data, idx_base)
                offs = [(i, o * 4) for i, o in enumerate(raw) if o != 0xFFFF]
            elif flags & 0x01:  # FLAG_SPARSE
                pairs = struct.unpack_from(f'<{ecount * 2}H', data, idx_base)
                offs = [(pairs[i], pairs[i + 1] * 4) for i in range(0, len(pairs), 2)]
            else:
                raw = struct.unpack_from(f'<{ecount}I', data, idx_base)
                offs = [(i, o) for i, o in enumerate(raw) if o != 0xFFFFFFFF]
            hit = next(((i, o) for i, o in offs if i == entry_index), None)
            if hit is None:
                return None
            at = base + hit[1]
            esz, eflags, _ekey = struct.unpack_from('<HHI', data, at)
            if not (eflags & 0x0001):  # complex flag — a bag
                return None
            _parent, count = struct.unpack_from('<II', data, at + 8)
            bp = at + 16
            members = []
            for _ in range(count):
                _bname, bsz, _br0, btype, bval = struct.unpack_from('<IHBBI', data, bp)
                if btype == 0x01:      # reference — resolve through the arsc table
                    members.append(str(table.value(bval)))
                elif btype == 0x03:    # raw string — index into the global string pool
                    members.append(table.strings[bval])
                bp += 4 + bsz
            return members
        pos += cs2
    return None


def run(dl, apk=None):
    B, E = BINDINGS, EXPECTED
    store, config, delegate = B['store'], B['config'], B['delegate']
    check = Report()
    check.saw_apk = apk is not None

    # ---- preference store
    #
    # `k(String, Z)Z`, the boolean getter, used to be pinned here alongside these two. Nothing
    # emits or derives against it since the scrub patches stopped reading a boolean preference, and
    # a pin guarding nothing can only report a failure for a build that would have patched fine.
    # `b(String, I)I` stays despite also never being emitted: the parsed-int derivation identifies
    # its target by *excluding* it, so its disappearance would genuinely change that resolution.
    for sig, label in (
        (f'{store}->{E["store_singleton"]}({CONTEXT}){store}', 'singleton getter'),
        (f'{store}->b(Ljava/lang/String;I)I', 'getInt by string'),
    ):
        c, _ = body(dl, sig)
        check(f'store: {label}', c is not None, sig)

    # ---- undo delete
    dispatch = f'{LATIN_IME}->{E["dispatcher_name"]}({B["event"]})Z'
    c, ins = body(dl, dispatch)
    if check('undo: dispatcher exists', ins is not None, dispatch):
        check('undo: dispatcher register count', c['registers'] == E['dispatcher_registers'],
              f'got {c["registers"]}, expected {E["dispatcher_registers"]}')
        take_text = f'{B["scrub_state"]}->a(I)Ljava/lang/CharSequence;'
        hits = [i for i, (pc, n, a) in enumerate(ins) if take_text in a]
        if check('undo: takeText call is unique', len(hits) == 1, f'found {len(hits)}'):
            ti = hits[0]
            flag_field = f'{B["scrub_state"]}->{E["suppressed_field"]}:Z'
            flags = [i for i in range(ti - 1, max(1, ti - 13), -1)
                     if ins[i][1] == 'iget-boolean' and flag_field in ins[i][2]]
            if check('undo: suppression flag read in the anchor window', bool(flags), flag_field):
                fi = flags[0]
                flag_reg, flag_obj_reg = regs(ins[fi][2])[:2]
                check('undo: if-nez follows the flag read', ins[fi + 1][1] == 'if-nez',
                      ins[fi + 1][1])
                check('undo: the if-nez tests the flag register',
                      regs(ins[fi + 1][2])[:1] == [flag_reg])
                check('undo: scrub-state iget-object precedes the flag read',
                      ins[fi - 1][1] == 'iget-object'
                      and LATIN_IME in ins[fi - 1][2]
                      and ins[fi - 1][2].endswith(f':{B["scrub_state"]}'),
                      ins[fi - 1][2])
                state_reg, ime_reg = regs(ins[fi - 1][2])[:2]
                check('undo: flag read uses the loaded scrub-state register',
                      flag_obj_reg == state_reg,
                      f'flag_obj=v{flag_obj_reg}, state=v{state_reg}')
                check('undo: move-result precedes the scrub-state read',
                      ins[fi - 2][1] == 'move-result', ins[fi - 2][1])
                count_reg = regs(ins[fi - 2][2])[0]
                claimed = [count_reg, state_reg, ime_reg, flag_reg] + E['undo_scratch']
                check('undo: no register collision', len(set(claimed)) == len(claimed),
                      f'count=v{count_reg} state=v{state_reg} this=v{ime_reg} flag=v{flag_reg} '
                      f'scratch={E["undo_scratch"]}')
                d_disp, c_disp, _ = ddis.find(dispatch, dl)
                sw = verify.switch_case_targets(d_disp, c_disp, ins)
                ch = verify.catch_targets(d_disp, c_disp, ins)
                if_nez_pc = ins[fi + 1][0]
                target_m = re.search(r'-> (\d+)$', ins[fi + 1][2] or '')
                handled_pc = int(target_m.group(1)) if target_m else None
                free_insert = set(live_free(ins, c['registers'], if_nez_pc, sw, ch))
                free_handled = (set(live_free(ins, c['registers'], handled_pc, sw, ch))
                                if handled_pc is not None else set())
                scratch_set = set(E['undo_scratch'])
                check('undo: scratch registers are dead at insertion point',
                      scratch_set <= free_insert,
                      str(sorted(scratch_set - free_insert)))
                check('undo: scratch registers are dead at handled exit',
                      scratch_set <= free_handled,
                      str(sorted(scratch_set - free_handled)))

    # The IME's Context field used to be checked here, because the undo patch reached the
    # preference store through it to read an on/off toggle. Undo is unconditional now, so nothing
    # resolves a Context inside the dispatcher and there is nothing left to assert.

    # The undo cluster, resolved the way the patch resolves it: from the handler that performs
    # Gboard's own undo, anchored on the re-commit's *shape* rather than any name.
    #
    # Checking that a named method merely *exists* is what let `0.0.3-dev.1` ship broken. Four of
    # these share a signature with siblings on the same class — `AbstractIme->s`/`t`, the slot's
    # three `()Z` methods, its nine `()V` methods — so existence proves nothing. Only the call site
    # distinguishes them, and this mirrors that resolution so a drift shows up here first.
    slot = B['undo_slot']
    c, ins = body(dl, dispatch)
    if ins:
        anchors = [i for i, (pc, n, a) in enumerate(ins)
                   if n.startswith('invoke') and RECOMMIT_RE.match(a.split(', ')[-1])]
        if check('undo: the re-commit anchor is unique in the dispatcher', len(anchors) == 1,
                 f'found {len(anchors)} AbstractIme->…(L…;ZZ)V calls'):
            ai = anchors[0]
            resolved = ins[ai][2].split(', ')[-1]
            check('undo: resolved re-commit matches the expected one',
                  resolved == E['recommit'], f'stock calls {resolved}')
            check('undo: committable-text type matches the cast',
                  RECOMMIT_RE.match(resolved).group(1) == B['committable'],
                  f'stock casts to {RECOMMIT_RE.match(resolved).group(1)}')
            # An empty base declaration means the subclass override is what runs; that is exactly
            # why the two hooks are indistinguishable without this call site.
            c2, _ = body(dl, resolved.replace(ABSTRACT_IME, LATIN_IME))
            check('undo: LatinIme overrides the re-commit', c2 is not None)

            # The slot is the receiver of the call *returning* an Optional. Matching on the type
            # appearing anywhere would catch Optional's own isPresent/get instead.
            start = max(0, ai - E['recommit_window'])
            gets = [i for i in range(start, ai)
                    if ins[i][1].startswith('invoke')
                    and ins[i][2].split(', ')[-1].endswith(')Lj$/util/Optional;')]
            if check('undo: an Optional getter precedes the re-commit', bool(gets)):
                gi = gets[-1]
                got = ins[gi][2].split(', ')[-1]
                slot_reg = regs(ins[gi][2])[0]
                check('undo: the Optional getter is on the expected slot',
                      got.startswith(slot), f'resolved slot is {got.split("->")[0]}')

                def on_slot(i, ret):
                    d_ = ins[i][2].split(', ')[-1]
                    return (ins[i][1].startswith('invoke') and d_.startswith(slot)
                            and d_.endswith(f'(){ret}') and regs(ins[i][2])[:1] == [slot_reg])

                avail = [ins[i][2].split(', ')[-1]
                         for i in range(gi - 1, start - 1, -1) if on_slot(i, 'Z')]
                clear = [ins[i][2].split(', ')[-1]
                         for i in range(ai + 1, min(len(ins), ai + 1 + E['recommit_window']))
                         if on_slot(i, 'V')]
                check('undo: resolved availability check',
                      bool(avail) and avail[0] == E['slot_available'],
                      f'resolved {avail[:1]}, expected {E["slot_available"]}')
                check('undo: resolved slot clear', bool(clear) and clear[0] == E['slot_clear'],
                      f'resolved {clear[:1]}, expected {E["slot_clear"]}')

                fields = [ins[i][2].split(', ')[-1]
                          for i in range(gi - 1, start - 1, -1)
                          if ins[i][1] == 'iget-object' and regs(ins[i][2])[:1] == [slot_reg]]
                check('undo: resolved slot field', bool(fields) and fields[0] == E['slot_field'],
                      f'resolved {fields[:1]}, expected {E["slot_field"]}')

    # Store members whose signature is NOT unique, so the patches derive them by behaviour. These
    # mirror that derivation; a mismatch means the letter has moved onto the sibling.
    def sole_with_signature(owner, signature, calling=None, not_calling=None):
        d_, sup_, cd_ = find_class(dl, owner)
        out = []
        for m in (d_.class_methods(cd_) if cd_ else []):
            desc, af_, co_ = m
            if not desc.endswith(signature):
                continue
            c_ = d_.code(co_)
            calls = ''
            if c_:
                calls = ' '.join(str(r) for _, _, _, r in d_.walk(c_) if r)
            if calling and calling not in calls:
                continue
            if not_calling and not_calling in calls:
                continue
            out.append(desc)
        return out

    got = sole_with_signature(store, '(Ljava/lang/String;I)I',
                              not_calling='Ljava/lang/Integer;->parseInt')
    check('store: getInt resolves uniquely by behaviour', len(got) == 1 and got[0] == E['get_int'],
          f'resolved {got}, expected {E["get_int"]}')

    d, sup, cd = find_class(dl, LATIN_IME)
    held = [fd for fd, static in class_fields(d, cd)
            if fd.endswith(f'->{E["undo_slot_field"]}:{slot}')]
    check('undo: LatinIme holds the undo slot', len(held) == 1, str(held))

    # ---- swipe to delete
    ctor = f'{SCRUB_DELETE}-><init>({CONTEXT}{delegate})V'
    c, ins = body(dl, ctor)
    # The patch now replaces the keycode constant outright rather than reading a preference to
    # decide it, so the checks that proved three registers dead here are gone with the insertion
    # they justified — the free-register scan, the all-arguments-are-consts window, and the Context
    # parameter's liveness. What remains is what still has to be true: exactly one keycode constant,
    # and it is the one feeding the config.
    if check('scrubdelete: delete ctor exists', ins is not None, ctor):
        keys = [i for i, (pc, n, a) in enumerate(ins)
                if n == 'const/16' and a.endswith(f'#{E["stock_start_keycode"]}')]
        cfgs = [i for i, (pc, n, a) in enumerate(ins) if f'{config}-><init>(IZIIIIII)V' in a]
        ok_k = check('scrubdelete: stock keycode constant is unique', len(keys) == 1,
                     f'found {len(keys)}')
        ok_c = check('scrubdelete: config ctor call is unique', len(cfgs) == 1,
                     f'found {len(cfgs)}')
        if ok_k and ok_c:
            check('scrubdelete: keycode precedes the config ctor', keys[0] < cfgs[0])
            # Only argument slot 1 is the start key; another matching register in the call is
            # unrelated. Check intervening writes, not just register-list membership.
            key_reg = regs(ins[keys[0]][2])[0]
            args = invoke_regs(ins[cfgs[0]][2])
            check('scrubdelete: the config ctor consumes the keycode register',
                  keys[0] < cfgs[0] and len(args) == 9 and args[1] == key_reg and
                  not writes_before(ins, key_reg, ins[keys[0]][0], ins[cfgs[0]][0]),
                  f'arg1={args[1:2]} constant=v{key_reg}')

    c, ins = body(dl, f'{SCRUB}->g(Landroid/view/MotionEvent;)V')
    if check('scrubdelete: g() exists', ins is not None):
        check('scrubdelete: g() register count', c['registers'] == E['scrub_g_registers'],
              f'got {c["registers"]}')
        reads = [i for i, (pc, n, a) in enumerate(ins)
                 if n == 'iget' and f'{config}->a:I' in a]
        # The patch selects the gate by shape — the read `if-ne` tests — because it adds a second
        # read of the same field for the full-height rect. Both predicates hold on a stock dex.
        gated = [i for i in reads if ins[i + 1][1] == 'if-ne']
        if check('scrubdelete: start-key read is unique', len(reads) == 1, f'found {len(reads)}'):
            gate = ins[reads[0] + 1]
            check('scrubdelete: if-ne follows the read', gate[1] == 'if-ne', gate[1])
            check('scrubdelete: the if-ne compares that register',
                  regs(ins[reads[0]][2])[0] in regs(gate[2])[:2])
        check('scrubdelete: exactly one if-ne-gated start-key read', len(gated) == 1,
              f'found {len(gated)}')
        # All reads must go through one object register, which is how trackAcrossFullKeyboard
        # finds the config without depending on which patch edited g() first.
        objs = {regs(ins[i][2])[1] for i in reads}
        check('scrubdelete: start-key reads share one object register', len(objs) == 1, str(objs))

        # ---- the tracking rect, which trackAcrossFullKeyboard gives the full keyboard height
        rect_regs = {}
        for edge in ('left', 'right', 'top', 'bottom'):
            w = [i for i, (pc, n, a) in enumerate(ins)
                 if n == 'iput' and f'Landroid/graphics/Rect;->{edge}:I' in a]
            if check(f'scrubdelete: one write to Rect.{edge}', len(w) == 1, f'found {len(w)}'):
                rect_regs[edge] = regs(ins[w[0]][2])
        check('scrubdelete: every Rect edge is the same object',
              len({v[1] for v in rect_regs.values()}) == 1,
              str({k: v[1] for k, v in rect_regs.items()}))
        # The full-height override is inserted after the `bottom` write and rewrites both edges,
        # which is only sound if the stock `top` write happened first. A build that swapped them
        # would silently reopen the top of the corridor.
        order = {e: [i for i, (pc, n, a) in enumerate(ins)
                     if n == 'iput' and f'Landroid/graphics/Rect;->{e}:I' in a]
                 for e in ('top', 'bottom')}
        check('scrubdelete: the top edge is written before the bottom edge',
              all(order[e] for e in order) and order['top'][0] < order['bottom'][0],
              str(order))

        width = [i for i, (pc, n, a) in enumerate(ins)
                 if f'{KEYBOARD_VIEW}->getWidth()I' in a]
        # Gboard's own full-width override is the precedent the vertical edit mirrors. If it ever
        # stops widening horizontally, "we widen the other axis the same way" needs re-examining.
        if check('scrubdelete: getWidth is called once in g()', len(width) == 1,
                 f'found {len(width)}'):
            bottom = [i for i, (pc, n, a) in enumerate(ins)
                      if n == 'iput' and 'Landroid/graphics/Rect;->bottom:I' in a]
            check('scrubdelete: getWidth precedes the bottom write',
                  bool(bottom) and width[0] < bottom[0])
        # The stock outset that the full-height write replaces the effect of. `unop82` is
        # int-to-float and `unop87` float-to-int; c7 is sub-float/2addr and c6 add-float/2addr, so
        # this confirms the top edge is widened upward and the bottom downward — an outset, not an
        # inset, whatever the field is named.
        outset = [n for pc, n, a in ins if n in ('binop2addrc6', 'binop2addrc7')]
        check('scrubdelete: the stock rect outset is one sub + one add',
              outset.count('binop2addrc7') >= 1 and outset.count('binop2addrc6') >= 1,
              str(outset))

        # The three registers the inserted block reads have to still hold what it assumes at the
        # insertion point. This is the argument the patch cannot make for itself — it derives each
        # register from the instruction that loads it and then trusts it across a gap — so it is
        # made here instead, against the real method body.
        bottom_writes = [pc for pc, n, a in ins
                         if n == 'iput' and 'Landroid/graphics/Rect;->bottom:I' in a]
        if check('scrubdelete: register-survival inputs are present',
                 bool(rect_regs) and bool(width) and bool(reads) and
                 'bottom' in rect_regs and len(bottom_writes) == 1):
            bottom_pc = bottom_writes[0]
            loads = {
                'config': (regs(ins[reads[0]][2])[1], f':{config}'),
                'keyboard view': (regs(ins[width[0]][2])[0], f'{SCRUB}->d:'),
                'rect': (rect_regs['bottom'][1], f'{SCRUB}->h:'),
            }
            for what, (reg, marker) in loads.items():
                src = [pc for pc, n, a in ins
                       if n == 'iget-object' and marker in a and regs(a)[:1] == [reg]
                       and pc < bottom_pc]
                if not check(f'scrubdelete: the {what} register is loaded in g()', bool(src),
                             f'v{reg} {marker}'):
                    continue
                clobbered = writes_before(ins, reg, max(src), bottom_pc)
                check(f'scrubdelete: the {what} register survives to the insertion point',
                      not clobbered, f'v{reg} rewritten at {clobbered}')

    # ---- tuning
    c, _ = body(dl, f'{SCRUB}-><init>({CONTEXT}{delegate}{config})V')
    check('tuning: 3-arg engine ctor register count',
          c is not None and c['registers'] == E['engine_ctor_registers'],
          f'got {c and c["registers"]}')
    c, _ = body(dl, f'{SCRUB}-><init>({CONTEXT}{delegate}{config}J)V')
    check('tuning: 4-arg engine ctor exists', c is not None)

    handler_ctx = find_instance_field(dl, SCRUB, E['handler_context_field'])
    check('tuning: handler Context field resolves', handler_ctx is not None, str(handler_ctx))
    check('tuning: it is inherited, not declared',
          bool(handler_ctx) and handler_ctx.startswith(ABSTRACT_HANDLER), str(handler_ctx))
    check('tuning: its value is a Context',
          bool(handler_ctx) and handler_ctx.endswith(':' + CONTEXT))
    chain = superclass_chain(dl, SCRUB)
    check('tuning: `this` in r() can legally read it', ABSTRACT_HANDLER in chain, str(chain))

    # ---- start-key recovery, for the backspace-keeps-stock-behaviour edits
    c, ins = body(dl, f'{SCRUB}->g(Landroid/view/MotionEvent;)V')
    if ins:
        views = [i for i, (pc, n, a) in enumerate(ins)
                 if n == 'iput-object' and a.endswith(':Landroid/view/View;')]
        check('startkey: one View field written in g()', len(views) == 1, f'found {len(views)}')
        kd = [i for i, (pc, n, a) in enumerate(ins)
              if n.startswith('invoke') and a.endswith(f"){B['start_key_holder']}")]
        if check(f"startkey: one no-arg call returning {B['start_key_holder']}", len(kd) == 1, f'found {len(kd)}'):
            # The chain is walked back from that unique anchor; f() itself is called twice, so it
            # can only be identified by which call feeds the key-data accessor.
            action_reg = regs(ins[kd[0]][2])[0]
            ri = [i for i in range(kd[0] - 1, -1, -1)
                  if ins[i][1] == 'move-result-object' and regs(ins[i][2])[0] == action_reg]
            if check('startkey: the ActionDef feeding it is produced in g()', bool(ri)):
                acc = ins[ri[0] - 1][2]
                check('startkey: it comes from an ActionDef accessor',
                      acc.endswith(')Lcom/google/android/libraries/inputmethod/metadata/ActionDef;'),
                      acc[-60:])
                sel_reg = regs(acc.split('}')[0])[1]
                si = [i for i in range(ri[0] - 2, -1, -1)
                      if ins[i][1] == 'sget-object' and regs(ins[i][2])[0] == sel_reg]
                check('startkey: its action selector is loaded in g()', bool(si))
                # Two Lpuc; statics are read in g(); the walk must land on the one the gate uses.
                if si:
                    sels = [a for pc, n, a in ins if n == 'sget-object' and B['key_selector'] in a]
                    check('startkey: the selector is disambiguated, not guessed', len(sels) > 1,
                          f'only {len(sels)} candidate(s) — check is not discriminating')
        kc = [i for i, (pc, n, a) in enumerate(ins) if n == 'iget' and f"{B['start_key_holder']}->" in a]
        check('startkey: one Lpva; field read in g()', len(kc) == 1, f'found {len(kc)}')

    c, ins = body(dl, f'{SCRUB}->q(Landroid/view/MotionEvent;Z)V')
    if check('tuning: r() exists', ins is not None):
        check('tuning: r() register count', c['registers'] == E['scrub_r_registers'],
              f'got {c["registers"]}')
        box = [i for i, (pc, n, a) in enumerate(ins) if 'Ljava/lang/Integer;->valueOf(I)' in a]
        if check('tuning: Integer.valueOf is unique', len(box) == 1, f'found {len(box)}'):
            count_reg = regs(ins[box[0]][2])[0]
            # binop2addrb2 is 0xb2 (mul-int/2addr) and binop92 is 0x92 (mul-int); dis.py prints
            # arithmetic as family placeholders that encode the opcode byte directly.
            prod = [i for i, (pc, n, a) in enumerate(ins)
                    if n in ('binop2addrb2', 'binop92') and regs(a)[:1] == [count_reg]]
            ok = check('tuning: exactly two count producers', len(prod) == 2,
                       f'found {len(prod)} writing v{count_reg}')
            scratch = E['clamp_scratch']
            this_reg = c['registers'] - 3
            check('tuning: scratch is distinct from count and this',
                  count_reg not in scratch and this_reg not in scratch,
                  f'count=v{count_reg} this=v{this_reg} scratch={scratch}')
            check('tuning: scratch fits a 35c invoke', all(r < 16 for r in scratch))
            if ok:
                # Both insertion points, by backward liveness over the real control-flow graph.
                # This replaced a textual "every register mentioned at or after the convergence"
                # scan that covered only the *last* producer -- and the emission inserts after each
                # of them. The patch-time copy of this check is deliberately basic-block scoped and
                # cannot answer for either site; this is the one that actually proves it.
                for site in prod:
                    at = ins[site + 1][0]
                    free = set(live_free(ins, c['registers'], at))
                    check(f'tuning: scratch is dead at the insertion point after pc {ins[site][0]}',
                          set(scratch) <= free,
                          f'scratch={scratch} still live={sorted(set(scratch) - free)}')

    # ---- text editing buttons
    #
    # Both insertion points are derived structurally rather than named, so what these checks guard
    # is the *shape* the derivation relies on -- that each one still resolves to exactly one method.
    # A second match is as much a failure as none: the patch would pick one and give no sign.
    seed_literals = set(E['buttons_seed_literals'])
    keycode = E['buttons_runnable_keycode']
    keycode_masked = keycode & 0xffffffff
    seeds, splits, runners = [], [], []
    # Every method that reads an int field, by field. Collected here because the hotkey labels rest
    # on nothing outside one accessor reading the access point's label *resource id* -- see the
    # check further down -- and a second sweep to answer that would double how long preflight takes.
    int_reads = {}
    for dex in dl:
        for cls_name, _af, cls_data in dex.classes():
            if not cls_data:
                continue
            for m_name, _maf, m_off in dex.class_methods(cls_data):
                if not m_off:
                    continue
                try:
                    mc = dex.code(m_off)
                except Exception:
                    continue
                lits, calls = set(), []
                for _pc, _op, mn, txt in dex.walk(mc):
                    if mn and mn.startswith('const') and txt:
                        try:
                            lits.add(int(txt, 16))
                        except ValueError:
                            pass
                    elif mn and mn.startswith('invoke') and txt:
                        calls.append(txt)
                    elif mn == 'iget' and txt:
                        int_reads.setdefault(txt, set()).add(m_name)
                if seed_literals <= lits:
                    seeds.append(m_name)
                if m_name.endswith('(Ljava/util/List;)V'):
                    subs = calls.count('Ljava/util/List;->subList(II)Ljava/util/List;')
                    if subs == 2 and 'Ljava/lang/Math;->min(II)I' in calls:
                        splits.append(m_name)
                # The dispatcher that makes the button do anything: it both sees the Runnable
                # keycode and calls run(). Two other classes test that keycode and *decline* it,
                # so "something mentions the keycode" would be the wrong test.
                #
                # The keycode reaches the real dispatcher through a packed-switch, so it is not a
                # literal there and switch_keys is what finds it. Checking only `lits` reports the
                # dispatcher missing on a build where it is present and working.
                if 'Ljava/lang/Runnable;->run()V' in calls:
                    if (keycode in lits or keycode_masked in lits
                            or keycode in switch_keys(dex, mc)):
                        runners.append(m_name)

    check('buttons: a dispatcher turns the Runnable keycode into run()', bool(runners),
          f'no method both sees {hex(keycode_masked)} and calls Runnable.run()')

    if check('buttons: exactly one access-point seed method', len(seeds) == 1, str(seeds)):
        c, ins = body(dl, seeds[0])
        # The setters are told apart by the literal handed to each, so each literal must appear
        # once. Two occurrences and the derivation picks the first, silently.
        for want in E['buttons_seed_literals']:
            n = sum(1 for _pc, mn, a in ins
                    if mn.startswith('const') and re.search(r'0x[0-9a-f]+', a)
                    and int(re.search(r'0x[0-9a-f]+', a).group(), 16) == want)
            check(f'buttons: seed loads {hex(want)} exactly once', n == 1, f'found {n}')
        # `args` is "{v0, v1}, Lowner;->name(...)ret" -- the descriptor is what follows the
        # register list, so parsing has to drop that first.
        def called(a):
            return a.split('}, ')[-1]

        def field_of(a):
            """The field descriptor an iget/iput operand text ends with."""
            return a.rsplit(', ', 1)[-1].strip()

        builder = access_point = None
        opening = ins[0] if ins else None
        if (opening and opening[1] == 'invoke-static' and
                '()' in called(opening[2]) and not called(opening[2]).endswith(')V')):
            builder = called(opening[2]).split(')')[-1]
            access_point = called(opening[2]).split('->')[0]
        if check('buttons: the seed opens with a static builder factory', builder is not None):
            setters = [called(a) for _pc, mn, a in ins
                       if mn.startswith('invoke') and called(a).startswith(f'{builder}->')
                       and called(a).endswith('(I)V')]
            # Distinct, not merely three calls. The patch tells the icon, label and content
            # description apart *by which setter each literal reaches*; if all three literals
            # came to reach the same setter, counting call sites would still say three and the
            # button would be built with two of its three properties silently unset.
            check('buttons: it drives three distinct (I)V setters',
                  len(set(setters)) == 3, f'found {len(set(setters))} distinct of {len(setters)}')
            # The very ambiguity the derivation exists to route around -- if this ever drops to
            # one, naming the setter would have been safe and this machinery is over-built.
            d_b, sup_b, cd_b = find_class(dl, builder)
            if check('buttons: the builder class is present', d_b is not None):
                same = [m for m, _a, _o in d_b.class_methods(cd_b) if m.endswith('(I)V')]
                check('buttons: (I)V is still ambiguous on the builder', len(same) > 1,
                      f'only {len(same)}: naming it would now be safe')
                # Mirrors the patch's soleBuilderMethod assertions. All four, not three -- the
                # build method is as much a derivation as the setters, and leaving it out means a
                # Gboard bump that grows a sibling returning the access-point type reports green
                # here and throws at apply time.
                for sig, what in (('(Ljava/lang/String;)V', 'id setter'),
                                  ('(Ljava/lang/Runnable;)V', 'action setter'),
                                  ('(Ljava/lang/String;Ljava/lang/Object;)V', 'extras setter'),
                                  (f'(){access_point}', 'build method')):
                    n = sum(1 for m, _a, _o in d_b.class_methods(cd_b) if m.endswith(sig))
                    check(f'buttons: exactly one {what} on the builder', n == 1, f'found {n}')

                # The other half of the mechanism: the action setter is what bakes the keycode the
                # dispatcher above switches on. If it stops doing that, the button still builds
                # and still renders, and tapping it does nothing at all.
                action = next((m for m, _a, _o in d_b.class_methods(cd_b)
                               if m.endswith('(Ljava/lang/Runnable;)V')), None)
                if check('buttons: the builder has a Runnable setter to inspect', action):
                    _ac, a_ins = body(dl, action)
                    lits = set()
                    for _pc, mn, a in a_ins or []:
                        m = re.search(r'#(-?0x[0-9a-f]+|-?\d+)', a)
                        if mn.startswith('const') and m:
                            lits.add(int(m.group(1), 0) & 0xffffffff)
                    check('buttons: the action setter still bakes the Runnable keycode',
                          keycode_masked in lits,
                          f'{hex(keycode_masked)} not among {sorted(hex(x) for x in lits)}')

                # ---- how the setters are told apart, and where a literal label goes
                #
                # The builder is generated code that refuses to build an incomplete access point
                # and names what is missing. Each property it names is tested against one bit of a
                # completeness mask, and exactly one (I)V setter writes that bit -- so a bit leads
                # from a setter to a *string literal* naming what it sets, which is the one kind of
                # anchor R8 cannot rename.
                #
                # Everything below mirrors resolveAccessPointBuilder step for step. It replaced a
                # derivation that read the setters off the values Gboard's seed handed them, which
                # could not tell the label from the content description because the seed passes
                # both the same string. That was harmless while both were set to the same text and
                # is not harmless now: a hotkey's label is a literal written beside the label
                # resource id, and writing it beside the content description instead would leave
                # every hotkey on the bar named "Text editing".
                build = next((m for m, _a, _o in d_b.class_methods(cd_b)
                              if m.endswith(f'(){access_point}')), None)
                if check('buttons: the builder has a build method to inspect', build):
                    _bc, b_ins = body(dl, build)
                    b_ins = b_ins or []

                    masks ={field_of(a) for _pc, mn, a in b_ins if mn == 'iget-byte'}
                    if check('buttons: the builder has one completeness mask',
                             len(masks) == 1, f'byte fields read: {sorted(masks)}'):
                        mask = masks.pop()

                        # bit -> (setter, the int field it writes). The mask write is what tells a
                        # property setter from the builder's other (I)V methods: one of those is a
                        # convenience that sets several properties at once, and it loads a
                        # bit-shaped literal of its own while writing no mask at all.
                        by_bit = {}
                        for m, _a, _o in d_b.class_methods(cd_b):
                            if not m.endswith('(I)V'):
                                continue
                            _sc, s_ins = body(dl, m)
                            s_ins = s_ins or []
                            if not any(mn == 'iput-byte' and field_of(a) == mask
                                       for _pc, mn, a in s_ins):
                                continue
                            bits = [literal_of(a) for _pc, _mn, a in s_ins
                                    if literal_of(a) is not None]
                            written = [field_of(a) for _pc, mn, a in s_ins if mn == 'iput']
                            if check(f'buttons: {m.split("->")[1]} contributes one bit and one '
                                     f'field', len(bits) == 1 and len(written) == 1,
                                     f'bits={bits} fields={written}'):
                                check(f'buttons: bit {bits[0]} of the mask has one setter',
                                      bits[0] not in by_bit,
                                      f'{m} and {by_bit.get(bits[0], (None,))[0]} share it')
                                by_bit[bits[0]] = (m, written[0])

                        resource_fields = {}
                        for name in E['hotkey_properties']:
                            named = [i for i, (_pc, _mn, a) in enumerate(b_ins)
                                     if a.endswith(repr(name))]
                            if not check(f'buttons: the builder names the{name} property once',
                                         len(named) == 1, f'found {len(named)}'):
                                continue
                            tested = next((literal_of(a) for _pc, _mn, a
                                           in reversed(b_ins[:named[0]])
                                           if literal_of(a) is not None), None)
                            if check(f'buttons: a mask bit precedes the{name} property',
                                     tested is not None):
                                if check(f'buttons: bit {tested} for{name} has a setter',
                                         tested in by_bit,
                                         f'known bits {sorted(by_bit)}'):
                                    resource_fields[name] = by_bit[tested][1]

                        # The literal that pairs with a resource id. `build` reads the builder's
                        # fields straight into the constructor's argument registers, in constructor
                        # order, and the generated constructor takes each property as a resource id
                        # *immediately* followed by its literal -- so the literal is the very next
                        # field read.
                        #
                        # Adjacency, not "the next String somewhere after". Only some properties
                        # carry a String literal: the icon's is an Icon, so a looser rule walks
                        # past it and lands on the label's, reporting a field that belongs to a
                        # different property. This check is how that was found.
                        id_setter = next((m for m, _a, _o in d_b.class_methods(cd_b)
                                          if m.endswith('(Ljava/lang/String;)V')), None)
                        _ic, id_ins = body(dl, id_setter) if id_setter else (None, [])
                        id_fields = [field_of(a) for _pc, mn, a in id_ins or []
                                     if mn == 'iput-object']

                        literals = {}
                        for name in E['hotkey_literal_properties']:
                            resource = resource_fields.get(name)
                            if resource is None:
                                continue
                            at = next((i for i, (_pc, mn, a) in enumerate(b_ins)
                                       if mn == 'iget' and field_of(a) == resource), None)
                            if not check(f'buttons: build reads the{name} resource id',
                                         at is not None, f'{resource} never read'):
                                continue
                            after = next(((mn, field_of(a)) for _pc, mn, a in b_ins[at + 1:]
                                          if mn.startswith('iget')), None)
                            if not check(f'buttons: a field follows it for{name}', after):
                                continue
                            if check(f'buttons: the{name} literal is a String',
                                     after[0] == 'iget-object'
                                     and after[1].endswith(':Ljava/lang/String;'),
                                     f'{after[1]} follows {resource}'):
                                check(f'buttons: the{name} literal is not the access point id',
                                      after[1] not in id_fields,
                                      f'{after[1]} is what the id setter writes')
                                literals[name] = after[1]

                        check('buttons: the label and content description have separate literals',
                              len(set(literals.values())) == len(literals),
                              f'{literals}')

            # ---- the one thing a hotkey's label rests on
            #
            # A hotkey has no Gboard string to name it, so the patch sets the label *resource id*
            # to zero and writes the user's snippet into the literal beside it. That is only sound
            # because the accessor below is the only thing that reads the resource id: anything
            # rendering from it directly would draw an empty name on every hotkey, and nothing
            # short of a device would say so.
            d_a, _sup_a, cd_a = find_class(dl, access_point)
            if check('buttons: the access point class is present', d_a is not None):
                accessors = [m for m, _a, _o in d_a.class_methods(cd_a)
                             if m.endswith('(Landroid/content/Context;)Ljava/lang/String;')]
                if check('buttons: exactly one label accessor on the access point',
                         len(accessors) == 1, str(accessors)):
                    _hc, h_ins = body(dl, accessors[0])
                    h_ins = h_ins or []
                    ints = [field_of(a) for _pc, mn, a in h_ins if mn == 'iget']
                    strings = [field_of(a) for _pc, mn, a in h_ins if mn == 'iget-object']
                    if check('buttons: the accessor reads one resource id and one String',
                             len(ints) == 1 and len(strings) == 1,
                             f'ints={ints} strings={strings}'):
                        check('buttons: it falls back to the literal when the id is zero',
                              len(h_ins) > 1 and h_ins[0][1] == 'iget'
                              and h_ins[1][1] == 'if-eqz',
                              f'{[mn for _pc, mn, _a in h_ins[:3]]}')
                        readers = int_reads.get(ints[0], set())
                        check('buttons: the accessor is among the readers of the label id',
                              accessors[0] in readers, f'readers: {sorted(readers)}')
                        # equals, hashCode and the builder's copy constructor also read it, and
                        # none of them renders anything. Anything *outside* those two classes does.
                        outside = sorted(m for m in readers
                                         if not m.startswith(f'{access_point}->')
                                         and not m.startswith(f'{builder}->'))
                        check('buttons: nothing outside the access point reads the label id',
                              not outside, f'also read by {outside}')

                # ---- why a zero resource id is safe at all
                #
                # A hotkey hands the builder zero for its label and content description, and takes
                # the literal instead. The label is safe because only the accessor above reads it,
                # but the content description is *not* like that: four rendering methods read its
                # resource id straight off the access point and pass it to Context.getString.
                #
                # Every one of them guards with if-eqz first, so zero means "no resource" rather
                # than a lookup of resource 0 -- which would throw NotFoundException while the
                # toolbar is being built, on a keyboard, from a background of nothing. Nothing else
                # checks that, and it is the one fact standing between a hotkey and a crash loop.
                get_string = 'Landroid/content/Context;->getString(I)Ljava/lang/String;'
                unguarded = []
                examined = 0
                for field, methods in int_reads.items():
                    if not field.startswith(f'{access_point}->'):
                        continue
                    for m in methods:
                        _rc, r_ins = body(dl, m)
                        for i, (_pc, mn, a) in enumerate(r_ins or []):
                            if mn != 'iget' or field_of(a) != field:
                                continue
                            into = regs(a)[0]
                            ahead = (r_ins or [])[i + 1:i + 4]
                            uses = next((j for j, (_p, n, t) in enumerate(ahead)
                                         if n.startswith('invoke') and get_string in t
                                         and into in regs(t.split('}')[0])), None)
                            if uses is None:
                                continue
                            examined += 1
                            guarded = any(n.startswith('if-eqz') and regs(t)[:1] == [into]
                                          for _p, n, t in ahead[:uses])
                            if not guarded:
                                unguarded.append(f'{m} @{_pc} ({field})')
                check('buttons: every resource id read off the access point is zero-guarded',
                      examined >= 4 and not unguarded,
                      f'{examined} examined; {sorted(unguarded)} would call getString(0)')

    # The label id is the one fact this feature rests on that has NO anchor in the dex: unlike the
    # icon, 0x7f1404fb has zero const sites, because nothing in stock Gboard loads it the way the
    # patch does. So it cannot be checked without the resource table, and until the APK argument
    # existed this constant sat in EXPECTED asserted by nothing while its comment claimed
    # otherwise. A bump renumbers string resources, and the button would ship labelled with
    # whatever the id came to mean.
    if apk is None:
        check.skip('buttons: the label and icon ids still mean what they say',
                   'no APK given; pass one as the second argument to check resource ids')
    else:
        try:
            import zipfile

            import arsc
            table = arsc.load(zipfile.ZipFile(apk).read('resources.arsc'))
            zf = zipfile.ZipFile(apk)
            icon = table.name(E['buttons_seed_literals'][0])
            check('buttons: the seed icon id is still a drawable',
                  str(icon).startswith('drawable/'), f'reads {icon!r}')

            import re as _re
            import axml

            def glyph(rid):
                src = _re.search(r"res/[^']+\.xml", str(table.value(rid)))
                if not src:
                    return ''
                return ''.join(str(at.get('pathData', ''))
                               for _d, _t, at in axml.parse(zf.read(src.group(0))))

            # Every button's label and icon, none of which has any anchor in the dex: nothing in
            # stock Gboard loads either the way this patch does, so without the resource table they
            # would sit in EXPECTED asserted by nothing. A bump renumbers resources, and the buttons
            # would ship labelled and drawn as whatever the ids came to mean -- Copy wearing Paste's
            # icon is exactly the kind of wrong that looks deliberate.
            #
            # The icon is checked by *glyph*, not by type. A renumbering would still land on
            # something reading 'drawable/', so the path signature each was found by is the check.
            for name, label_id, icon_id, signature in E['buttons_resources']:
                if label_id is not None:
                    label = table.value(label_id)
                    check(f'buttons: the {name} label still reads "{name}"',
                          str(label).lower() == name.lower(),
                          f'{hex(label_id)} now reads {label!r}')
                drawable = table.name(icon_id)
                if check(f'buttons: the {name} icon id is still a drawable',
                         str(drawable).startswith('drawable/'), f'reads {drawable!r}'):
                    check(f'buttons: it is still the {name} glyph',
                          signature in glyph(icon_id),
                          f'{hex(icon_id)} no longer draws it')

        except Exception as exc:
            check('buttons: the label id still reads "Select all"', False,
                  f'could not read resources from {apk}: {exc}')

    # ---- native registration: the anchor for every toolbar button
    #
    # With the legacy split-method splice removed, the only insertion point left on the bar is
    # the controller's `<init>` tail, where each native button registers via `g(mic, true)`.
    # The class is pinned by the split-method owning it — the same `splits` symbol the old
    # scratch checks used to derive.
    if check('native: exactly one access-points split method', len(splits) == 1, str(splits)):
        controller = splits[0].split('->')[0]
        d_c, _sup_c, cd_c = find_class(dl, controller)
        if check('native: the bar controller class is present', d_c is not None, controller):
            # The registration call is the unique (ApType, Z)V whose body Lays.put's into the
            # registry map -- nothing else on the controller both takes that shape and writes
            # into `h`.
            registers = []
            for m_name, _af, m_off in d_c.class_methods(cd_c):
                if not m_off or not m_name.startswith(f'{controller}->'):
                    continue
                sig = re.match(r'^\S+->\w+\((L[\w/$;]+;)(Z)\)V$', m_name)
                if not sig:
                    continue
                mc = d_c.code(m_off)
                if mc is None:
                    continue
                walks = list(d_c.walk(mc))
                if any(f"{B['access_point_map']}->put(Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;"
                       in (t or '') for _p, _n, _mn, t in walks):
                    registers.append(m_name)
            if check('native: exactly one Lays.put-based register call on the controller',
                     len(registers) == 1, str(registers)):
                # The method name (`g`, or whatever it is on a future build) is NOT pinned on
                # purpose — R8 re-rolls it every release. The shape is the anchor.
                pass

            # The constructor the patch hooks: only two-argument <init> taking Context first.
            inits = [m for m, _a, _o in d_c.class_methods(cd_c)
                     if re.match(
                         rf'^{re.escape(controller)}-><init>\(Landroid/content/Context;L[\w/$;]+;\)V$',
                         m)]
            if check('native: exactly one (Context, ?) <init> on the controller',
                     len(inits) == 1, str(inits)):
                c, ins = body(dl, inits[0])
                check('native: the constructor register count',
                      c is not None and
                      c['registers'] == E['native_controller_init_registers'],
                      f'got {c and c["registers"]}, '
                      f'expected {E["native_controller_init_registers"]}')
                if ins is not None:
                    # The insertion goes before the last instruction. That only holds if the
                    # constructor really has a straight-line tail: `ins[-1]` is the single
                    # `return-void`, and nothing branches to it (i.e. it is genuinely the end of a
                    # fall-through path, not a shared epilogue).
                    #
                    # A backward-liveness scratch check would prove nothing here: at the final
                    # return-void nothing is live by construction, so the answer is vacuously
                    # "everything is dead". The property that matters is the CFG shape.
                    tail_pc, tail_mn, _ = ins[-1]
                    check('native: the <init> tail is a return-void',
                          tail_mn == 'return-void', f'got {tail_mn}')
                    # The goto/if targets reachable from this body. dis.disasm prints them as
                    # `-> N` where N is a code-unit pc.
                    targets = {int(m.group(1))
                               for _p, mn2, a2 in ins
                               if a2 and (m := re.search(r'-> (\d+)', a2))
                               and mn2.startswith(('goto', 'if-'))}
                    check('native: the <init> tail is not branch-targeted (single exit)',
                          tail_pc not in targets,
                          f'targets include the tail: {sorted(targets & {tail_pc})}')

    # Each id the native path registers has to be unclaimed — nothing in Gboard's own dex should
    # reference it. These are Flexboard-namespaced now, so this should hold trivially; it is kept
    # because the consequence of a collision has not changed. A Gboard that ever shipped a real
    # handler under one of these names would have ours clobber its entry in the controller's map,
    # silently, and the check costs one dex walk.
    for dorm_id in E['native_button_ids']:
        id_refs = []
        for dex in dl:
            for _cls_name, _af, cls_data in dex.classes():
                if not cls_data:
                    continue
                for m_name, _maf, m_off in dex.class_methods(cls_data):
                    if not m_off:
                        continue
                    try:
                        mc = dex.code(m_off)
                    except Exception:
                        continue
                    for _pc, _op, _mn, txt in dex.walk(mc):
                        if txt and txt.strip("'\"") == dorm_id:
                            id_refs.append(m_name)
                            break
        check(f'native: {dorm_id!r} has no references in the dex (shadow-safe)',
              not id_refs, f'referenced by {sorted(set(id_refs))}')

    # Every borrowed id has to be in the allowed-set string array, else the read filter strips it
    # from the persisted order. This check needs the ARSC table, so it only runs when the APK is
    # handed in.
    if apk is not None:
        try:
            import zipfile
            import arsc
            data = zipfile.ZipFile(apk).read('resources.arsc')
            table = arsc.load(data)
            target = E['native_allowed_array']
            tid = (target >> 16) & 0xff
            eidx = target & 0xffff
            members = _read_string_array(data, table, tid, eidx) or []
            check('native: the toolbar allowed-set array is readable',
                  bool(members), 'bag walk returned nothing usable')
            check('native: allowed-set array holds exactly the stock set',
                  len(members) == E['native_allowed_array_size'],
                  f'got {len(members)}, expected {E["native_allowed_array_size"]}')
            # Not the button ids: those are Flexboard's own and get spliced in by
            # toolbarIdAdmissionPatch, so their absence from the stock array is the expected state.
            # What has to be here is the sentinel the splice locates the array by.
            sentinel = E['native_allowed_set_sentinel']
            check(f'native: the allowed-set sentinel {sentinel!r} is in the array',
                  sentinel in members,
                  f'array has {len(members)} members; {sentinel!r} not among them')
        except Exception as exc:
            check('native: the toolbar allowed-set array is readable', False,
                  f'could not read from {apk}: {exc}')

    # The widening splice relies on the allowed set being built exactly once, from exactly this
    # constructor: getStringArray -> Lvxe immutable set -> one iput. A second reader or a move
    # to a phenotype flag would both make the array half of the seam stale silently.
    c, ins = body(dl, E['order_helper_init'])
    if check('native: order-helper <init> exists for the allowed-set seam', ins is not None):
        check('native: order-helper <init> register count',
              c['registers'] == E['order_helper_init_registers'], f'got {c["registers"]}')
        target = f'{E["native_allowed_array"]:#010x}'
        # Was a hardcoded copy of the id declared 1385 lines above, so repointing the pin
        # left this assertion happily confirming the old one.
        consts = [a for _, n, a in ins if n.startswith('const') and target in a]
        check('native: allowed-array id loaded once in <init>', len(consts) == 1, str(consts))
        reads = [a for _, n, a in ins if 'getStringArray' in a]
        check('native: one getStringArray call', len(reads) == 1, str(reads))
        stores = [a for _, n, a in ins
                  if n == 'iput-object' and a.rsplit(', ', 1)[-1].endswith(f":{B['immutable_set']}")]
        check('native: one immutable set is stored', len(stores) == 1, str(stores))

    # The per-open refresh seam (hotkeys re-register on every start-input): the module's
    # start-input method, the register count its tail-insert assumes, the field the live bar
    # controller rides on, and the module's Context getter.
    refresh = E['toolbar_refresh_method']
    c, ins = body(dl, refresh)
    if check('native: toolbar start-input method exists',
             ins is not None, refresh):
        check('native: toolbar start-input register count',
              c['registers'] == E['toolbar_refresh_registers'],
              f'got {c["registers"]}')
        returns = [row for row in ins if row[1].startswith('return')]
        check('native: toolbar start-input has one terminal return',
              len(returns) == 1 and ins[-1] == returns[0],
              f'returns={len(returns)} tail={ins[-1][1] if ins else "none"}')
        tail_pc = ins[-1][0]
        targeted = [(pc, n) for pc, n, a in ins if n.startswith(('goto', 'if-'))
                    and (a or '').endswith(f'-> {tail_pc}')]
        switches = [pc for pc, n, _a in ins if n.endswith('-switch') or n == 'payload']
        check('native: start-input return has no incoming branch that skips the refresh',
              not targeted and not switches, f'branches={targeted}, switches={switches}')
        # The refresh emission owns v0/v1/v2/v4 at the tail. Insertion sits ahead of the final
        # return, so the return's *operand* must be a parameter slot: a future build that leaves
        # the value in v0..v4 would have it clobbered by our blocks, with every other pin green.
        if ins:
            tail_regs = regs(ins[-1][2])
            check('native: the start-input return reads a parameter slot',
                  bool(tail_regs)
                  and all(r >= c['registers'] - c['ins'] for r in tail_regs),
                  f'tail reads v{tail_regs}; the refresh emission owns v0/v1/v2/v4')
    module_cls = B['toolbar_module']
    field_hits = []
    modules_with_field = []
    fn_sig = '(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z'
    for dex in dl:
        for typename, _af, cls_data in dex.classes():
            if not cls_data:
                continue
            if typename == module_cls:
                field_hits.extend(fd for fd, _static in class_fields(dex, cls_data)
                                  if fd.endswith(f':{B["bar_controller"]}'))
            declares_fn = any(mn.endswith(f'->fw{fn_sig}')
                              for mn, _maf, _co in dex.class_methods(cls_data))
            if declares_fn and any(fd.endswith(f':{B["bar_controller"]}')
                                   for fd, _st in class_fields(dex, cls_data)):
                modules_with_field.append(typename)
    check('native: module carries its bar-controller field', len(field_hits) == 1,
          f'found {len(field_hits)}: {field_hits}')
    # The patch resolves the toolbar module by "declares fn(...)Z AND has a bar-controller
    # field" * because the bare signature is the module-wide base API (75 modules on 18.0.3).
    check('native: the fn+controller-field selector uniquely resolves to the toolbar module',
          modules_with_field == [module_cls], str(modules_with_field))
    getter = f"{B['toolbar_module_base']}->ad()Landroid/content/Context;"
    c, ins = body(dl, getter)
    check('native: module Context getter exists', ins is not None, getter)


    # Read superclasses straight out of each class_def rather than resolving every class through
    # find_class, which is a scan per class and turns this into minutes.
    imes = []
    for dex in dl:
        for i in range(dex.cls_n):
            ci, _af, su, _io, _sf, _ao, _cd, _sv = struct.unpack_from(
                '<8I', dex.b, dex.cls_o + 32 * i)
            if su != 0xffffffff and dex.type(su) == 'Landroid/inputmethodservice/InputMethodService;':
                imes.append(dex.type(ci))
    if check('buttons: exactly one InputMethodService subclass', len(imes) == 1, str(imes)):
        c, ins = body(dl, f'{imes[0]}->onCreate()V')
        if check('buttons: it declares onCreate()V', ins is not None):
            check('buttons: its register count',
                  c['registers'] == E['buttons_oncreate_registers'], f'got {c["registers"]}')
            free = live_free(ins, c['registers'], 0)
            check('buttons: v0 is dead at onCreate entry', 0 in free, f'free={free}')

    # ---- forced preferences, suggested defaults and the crash recorder share this hook
    preference_hook = f'{LATIN_APP}->d({store})V'
    c, _ = body(dl, preference_hook)
    check('prefs: applyPreferenceValues exists', c is not None)
    maf = method_access_flags(dl, preference_hook)
    check('prefs: p0 is the Application, not a static method argument',
          maf is not None and not maf & 0x8, f'access={maf}')
    check('prefs: its register count', c is not None
          and c['registers'] == E['apply_preferences_registers'],
          f'got {c and c["registers"]}')
    # `this` plus the store. The seed passes p0 — the LatinApp, and so a Context — straight to the
    # extension, which is only sound if the parameter list is still the one that says so.
    check('prefs: its parameter words', c is not None
          and c['ins'] == E['apply_preferences_ins'], f'got {c and c["ins"]}')
    # ...and only encodable if p0 fits the four-bit register field of a 35c invoke. Emitting a `pN`
    # an invoke cannot address is what produced an unappliable bundle once before, and it is not
    # visible in Kotlin, in smali, or anywhere but on the phone that refuses the patch.
    if c is not None:
        receiver = c['registers'] - c['ins']
        check('prefs: p0 is addressable by a packed invoke',
              receiver < PACKED_INVOKE_REGISTER_LIMIT,
              f'p0 is v{receiver}; the seed would need move-object/from16 first')

    # All Gboard preference ids the extension still reads, including the old ratio for migration.
    if apk is None:
        check.skip('prefs: the preference ids still name the right settings',
                   'no APK given; pass one as the second argument to check resource ids')
    else:
        try:
            import zipfile

            import arsc
            table = arsc.load(zipfile.ZipFile(apk).read('resources.arsc'))
            for rid, key in E['gboard_preference_keys']:
                value = table.value(rid)
                check(f'prefs: {hex(rid)} still names {key}', str(value) == key,
                      f'reads {value!r}')
        except Exception as exc:
            check('prefs: the preference ids still name the right settings', False,
                  f'could not read resources from {apk}: {exc}')

    # ---- the native settings host
    #
    # The settings screen is Gboard's own fragment stack extended by one extension class, so the
    # pins are the seam that class docks onto: the base class must stay public and concrete with a
    # public no-arg constructor and a concrete `aA()`, and the row widget must still read its
    # attributes off the XML by literal name. A rename of any of it compiles the patch (the stub
    # module sees its own copy) and then fails at tap time on the phone.
    host = E['native_settings_host_fragment']
    d_host, sup_host, cd_host = find_class(dl, host)
    if check('settings: the fragment base class exists', cd_host is not None, host):
        # PUBLIC without ABSTRACT is the whole contract: concrete-ness is what lets the extension
        # subclass inherit every abstract-method implementation it will never see.
        af = class_access_flags(dl, host)
        check('settings: it is public and concrete',
              af is not None and af & 0x1 == 1 and af & 0x400 == 0,
              f'access={af is not None and hex(af)}')
        methods = list(d_host.class_methods(cd_host))
        abstracts = [m for m, af, co in methods if af & 0x400]
        check('settings: no abstract methods anywhere on it',
              not abstracts, str(abstracts))
        ctors = [af for m, af, co in methods if m == f'{host}-><init>()V']
        check('settings: a public no-arg constructor',
              bool(ctors) and ctors[0] & 0x1 == 1,
              f'access={ctors and hex(ctors[0])}')
        aa = [ (af, co) for m, af, co in methods if m == f'{host}->aA()I']
        check('settings: aA()I exists, public and concrete',
              bool(aa) and aa[0][0] & 0x1 == 1 and aa[0][0] & 0x410 == 0 and aa[0][1] != 0,
              f'access={aa and hex(aa[0][0])}')

    slider = E['native_settings_slider']
    d_sl, _sup_sl, cd_sl = find_class(dl, slider)
    if check('settings: the inline slider preference exists', cd_sl is not None, slider):
        ctor = f'{slider}-><init>({CONTEXT}Landroid/util/AttributeSet;)V'
        c, ins = body(dl, ctor)
        if check('settings: it keeps the XML-inflation constructor', ins is not None, ctor):
            literals = {a.split(' ', 1)[1].strip("'") for pc, n, a in ins
                        if n.startswith('const-string')}
            missing = [a for a in E['native_settings_slider_attrs'] if a not in literals]
            check('settings: its attributes are still read by literal name',
                  not missing, f'missing {missing}')

        # Persistence is what makes the whole screen real: the slider stores through these two,
        # and the fragment-lifecycle datastore hook only exists for instances of the ported
        # PreferenceFragmentCompat — our fragment's superclass chain.
        for sig in ('Landroidx/preference/Preference;->ae(Ljava/lang/String;)Z',
                    'Landroidx/preference/Preference;->w(Ljava/lang/String;)Ljava/lang/String;'):
            _, ins2 = body(dl, sig)
            check(f'settings: {sig.split("->")[1]} still on androidx Preference',
                  ins2 is not None, sig)
        chain = superclass_chain(dl, host)
        check('settings: the host base descends from the ported Fragment chain',
              B['ime_base'] in chain and '(not in dex)' not in chain, str(chain[-2:]))

    # ---- the extension's click seam: ay dispatch and the row letters
    #
    # The settings fragment overrides ay (the ported onPreferenceTreeClick), identifies rows
    # through the listener's m (findPreference), and rewrites them through n (setSummary) and
    # N (setIcon). The letters are R8 output and re-rolled every build, so what is pinned is the
    # *shape* behind each — a rename fails here instead of as a NoSuchMethodError at tap time —
    # PLUS the access flags: obfuscated-member pinning by shape alone once shipped
    # Preference.t (findPreference) as green while it sat there `protected`, an IllegalAccessError
    # waiting for the first tap. Every letter the extension calls is asserted public+concrete.
    pref = 'Landroidx/preference/Preference;'
    tree_listener = E['native_settings_tree_listener']
    manager = E['native_settings_manager']
    chain = superclass_chain(dl, host)
    if check('settings: the tree listener is on the host fragment chain',
             tree_listener in chain, str(chain)):
        d_tl, _sup_tl, cd_tl = find_class(dl, tree_listener)
        a_y = [(m, af, co) for m, af, co in d_tl.class_methods(cd_tl)
               if m == f'{tree_listener}->ay({pref})Z']
        check('settings: ay(Preference)Z on the tree listener, public and concrete',
              bool(a_y) and a_y[0][1] & 0x1 == 1 and a_y[0][1] & 0x410 == 0
              and a_y[0][2] != 0,
              f'access={a_y and hex(a_y[0][1])}')

    # The click path itself, with no name of its own: performClick's port reads the hosted
    # fragment off the manager and invokes ay through it. Every letter above could exist while
    # this wiring moves, which would compile and then dispatch nothing anywhere. The row-context
    # field j is pinned alongside because the settings dialogs reflect on it by name — a rename
    # is a silent fallback to the no-dialog path, noticed only by a missing popup.
    c, ins = body(dl, f'{pref}->I()V')
    if check('settings: the ported performClick exists', ins is not None):
        calls = [a.split(', ')[-1] for _pc, mn, a in ins if mn.startswith('invoke')]
        ay_calls = [a for a in calls if a.startswith(f'{tree_listener}->ay(')]
        check('settings: performClick dispatches to ay exactly once',
              len(ay_calls) == 1, str(ay_calls))
        reads = [a.rsplit(', ', 1)[-1] for _pc, mn, a in ins if mn.startswith('iget')]
        check('settings: performClick reads the manager, fragment and row-context fields',
              f'{pref}->k:{manager}' in reads
              and f'{manager}->d:{tree_listener}' in reads
              and f'{pref}->j:Landroid/content/Context;' in reads,
              str(reads))

    # m(CharSequence) — PreferenceFragmentCompat.findPreference, the extension's row identity
    # source. With no getKey to dispatch on, a row is identified by looking its key up in the
    # screen tree and comparing the tapped instance. NOTE what this is NOT: Preference's own
    # findPreference (t(String)) survives R8 protected, so calling it from the fragment would
    # compile against the stub and throw IllegalAccessError at tap time — which is also why every
    # letter below asserts its access flags, not just its shape. The shape here: read the
    # manager field off the fragment, delegate to the manager's key lookup.
    d_tl, _s_t, cd_tl = find_class(dl, tree_listener)
    d_fp = [(m, af, co) for m, af, co in d_tl.class_methods(cd_tl)
            if m == f'{tree_listener}->m(Ljava/lang/CharSequence;){pref}'] \
        if cd_tl else []
    check('settings: m(CharSequence)Preference on the tree listener, public',
           bool(d_fp) and d_fp[0][1] & 0x1 == 1 and d_fp[0][1] & 0x400 == 0
           and d_fp[0][1] & 0x10 == 0x10 and d_fp[0][2] != 0,
          f'access={d_fp and hex(d_fp[0][1])}')
    c, ins = body(dl, f'{tree_listener}->m(Ljava/lang/CharSequence;){pref}')
    if check('settings: m(CharSequence)Preference has a body', ins is not None):
        refs = [a.rsplit(', ', 1)[-1] for _pc, _mn, a in ins]
        check('settings: m delegates to the manager key lookup',
              f'{tree_listener}->b:{manager}' in refs
              and f'{manager}->d(Ljava/lang/CharSequence;){pref}' in refs,
              str(refs))

    # Every remaining row-letter the extension calls must stay public AND concrete — a shape
    # match alone once shipped a protected findPreference as green.
    def public_concrete(owner, member):
        d_x, _s, cd_x = find_class(dl, owner)
        if d_x is None:
            return None
        hits = [(af, co) for m, af, co in d_x.class_methods(cd_x)
                if m == f'{owner}->{member}']
        return hits if hits else None

    # n(CharSequence) — setSummary, told apart from its sibling setter by the throw only it
    # carries; the string is the anchor because R8 cannot rename it.
    pc_n = public_concrete(pref, 'n(Ljava/lang/CharSequence;)V')
    check('settings: n(CharSequence)V is public and concrete',
          bool(pc_n) and pc_n[0][0] & 0x1 == 1 and pc_n[0][0] & 0x400 == 0
          and pc_n[0][1] != 0,
          f'access={pc_n and hex(pc_n[0][0])}')
    c, ins = body(dl, f'{pref}->n(Ljava/lang/CharSequence;)V')
    if check('settings: n(CharSequence)V exists', ins is not None):
        strings = [a for _pc, mn, a in ins if mn.startswith('const-string')]
        check("settings: n is the provider-guarded summary setter",
              any('SummaryProvider' in a for a in strings), str(strings))

    # N(Drawable) — setIcon: writes the icon field, clears the resource id, notifies. Both field
    # writes are the identity; a rename that left them behind would draw nothing on a pick.
    pc_ni = public_concrete(pref, 'N(Landroid/graphics/drawable/Drawable;)V')
    check('settings: N(Drawable)V is public and concrete',
          bool(pc_ni) and pc_ni[0][0] & 0x1 == 1 and pc_ni[0][0] & 0x400 == 0
          and pc_ni[0][1] != 0,
          f'access={pc_ni and hex(pc_ni[0][0])}')
    c, ins = body(dl, f'{pref}->N(Landroid/graphics/drawable/Drawable;)V')
    if check('settings: N(Drawable)V exists', ins is not None):
        writes = [a.rsplit(', ', 1)[-1] for _pc, mn, a in ins if mn.startswith('iput')]
        check('settings: N writes the icon field and clears the resource id',
              f'{pref}->c:Landroid/graphics/drawable/Drawable;' in writes
              and f'{pref}->b:I' in writes,
              str(writes))

    # The composite dialog constructs a probe EditTextPreference on the spot to reach the layout
    # id on the DialogPreference chain. Pins: the 2-arg ctor exists, has a body, and is PUBLIC on
    # a public concrete class — an invoke-direct to anything less throws IllegalAccessError, an
    # Error that the dialogs' catch(Exception) fallback deliberately around would sail past. And
    # the chain really does pass through DialogPreference, whose `f` field the reflection walks
    # down to.
    etp = 'Landroidx/preference/EditTextPreference;'
    d_e, _s_e, cd_e = find_class(dl, etp)
    ctors = [(m, af, co) for m, af, co in (d_e.class_methods(cd_e) if cd_e else [])
             if m == f'{etp}-><init>({CONTEXT}Landroid/util/AttributeSet;)V']
    check('settings: the EditTextPreference 2-arg ctor exists, public and concrete',
          bool(ctors) and ctors[0][1] & 0x1 == 1 and ctors[0][1] & 0x400 == 0
          and ctors[0][2] != 0,
          f'access={ctors and hex(ctors[0][1])}')
    af = class_access_flags(dl, etp)
    check('settings: EditTextPreference is public and concrete',
          af is not None and af & 0x1 == 1 and af & 0x400 == 0,
          f'access={af is not None and hex(af)}')
    chain = superclass_chain(dl, etp)
    check('settings: EditTextPreference descends from DialogPreference',
          'Landroidx/preference/DialogPreference;' in chain, str(chain))

    # The stock editor-dialog borrow: the popups inflate Gboard's own editor-dialog layout, the
    # id learned at runtime off DialogPreference's `f` field (the dialogLayoutResId). Pins: the
    # ctor writes f from the theme/attr read (Lbav z call), and the dialog base (Lcej.e)
    # reads it — exactly once, or the layout may have moved readers without a write.
    dlg = 'Landroidx/preference/DialogPreference;'
    c, ins = body(dl, f'{dlg}-><init>(Landroid/content/Context;Landroid/util/AttributeSet;II)V')
    if check('settings: the DialogPreference ctor exists', ins is not None):
        z_calls = [a for _pc, _mn, a in ins if f"{B['fragment_host']}->z(" in a]
        writes = [a for _pc, mn, a in ins
                  if mn == 'iput' and a.rsplit(', ', 1)[-1] == f'{dlg}->f:I']
        check('settings: the dialog layout id comes from the theme read and lands in f',
              len(z_calls) == 1 and len(writes) == 1, f'z={z_calls} writes={writes}')
    c, ins = body(dl, f"{B['fragment_args']}->e(Landroid/os/Bundle;)V")
    if check('settings: the dialog base still reads the layout id', ins is not None):
        reads = [a for _pc, mn, a in ins
                 if mn.startswith('iget') and a.rsplit(', ', 1)[-1] == f'{dlg}->f:I']
        check('settings: exactly one reader of the layout id', len(reads) == 1, str(reads))

    # ---- bypass only the self-check call; the exported debug provider must keep using the
    # original verifier. Pin the bytecode seam, not the returns inside Lrzu; (no longer edited).
    sig_call = f'{B["sigcheck"]}->a({CONTEXT}Ljava/lang/String;)Z'
    c, ins = body(dl, f'{B["sigcheck_runner"]}->run()V')
    if check('bypass: own-startup runner exists', ins is not None):
        check('bypass: runner frame', c['registers'] == E['sigcheck_runner_registers'],
              f'got {c["registers"]}')
        sites = [i for i, (_pc, n, a) in enumerate(ins)
                 if n == 'invoke-static' and a.endswith(sig_call)]
        if check('bypass: exactly one call in the self-check runner', len(sites) == 1,
                 str(sites)):
            i = sites[0]
            check('bypass: it checks its own package', i >= 2 and
                  ins[i - 2][2].endswith(f'{CONTEXT}->getPackageName()Ljava/lang/String;'))
            result = ins[i + 1] if i + 1 < len(ins) else (-1, '', '')
            branch = ins[i + 2] if i + 2 < len(ins) else (-1, '', '')
            check('bypass: the branch reads the boolean result',
                  result[1] == 'move-result' and branch[1] == 'if-nez' and
                  regs(result[2])[:1] == regs(branch[2])[:1],
                  f'result={result}, branch={branch}')
            check('bypass: startup failure message still identifies the seam',
                  any(n == 'const-string' and 'APK is signed by unrecognized certificates: ' in a
                      for _pc, n, a in ins))

    # ---- hidden features
    #
    # A flag may own its zero and still share it forward with later flags. Pin the patch's
    # `isolating` decision, not just the const-string/const/4/factory triple.
    flag_factory = f"{B['flag_store']}->a(Ljava/lang/String;Z)Lodi;"
    hidden_src = os.path.join(os.path.dirname(__file__), '..', '..', 'patches', 'src', 'main',
                              'kotlin', 'dev', 'jz6', 'flexboard', 'patches', 'features',
                              'hiddenfeatures', 'HiddenFeaturesPatch.kt')
    if os.path.exists(hidden_src):
        with open(hidden_src, encoding='utf-8') as source:
            hidden_calls = declared_flag_calls(source.read())
    else:
        hidden_calls = []
    check('flags: the Hidden Features declaration is parsed', len(hidden_calls) == 1,
          f'{len(hidden_calls)} forceFlagsOn calls')
    hidden_forced = set().union(*(forced for forced, _isolated in hidden_calls))
    hidden_isolated = set().union(*(isolated for _forced, isolated in hidden_calls))
    check('flags: the pinned names match the patch declaration',
          hidden_forced == set(E['hidden_feature_flags']) |
          {flag for flag, _sharer in E['hidden_feature_flags_shared']})
    for flag in E['hidden_feature_flags']:
        sites = []
        for d_ in dl:
            for _t, _af, cd_ in d_.classes():
                for desc_, _af2, co_ in d_.class_methods(cd_):
                    if not desc_.endswith('-><clinit>()V'):
                        continue
                    c_ = d_.code(co_)
                    if not c_:
                        continue
                    try:
                        ins_ = ddis.disasm(d_, c_)
                    except Exception:
                        continue
                    for i_, (_pc, mn_, a_) in enumerate(ins_):
                        if not mn_.startswith('const-string'):
                            continue
                        m_ = re.match(r"\s*v(\d+),\s*'(.*)'\s*$", a_ or '')
                        if m_ and m_.group(2) == flag:
                            sites.append((ins_, i_))
        if check(f'flags: one declaration of {flag}', len(sites) == 1, str(len(sites))):
            ins_, i_ = sites[0]
            inv = next((j for j in range(i_ + 1, min(i_ + 6, len(ins_)))
                        if flag_factory in (ins_[j][2] or '')), None)
            if check(f'flags: {flag} feeds the boolean flag factory', inv is not None):
                breg = [int(x) for x in re.findall(r'v(\d+)', ins_[inv][2].split('},')[0])][1]
                own = [j for j in range(i_ + 1, inv)
                       if ins_[j][1].startswith('const')
                       and re.match(rf"\s*v{breg},", ins_[j][2] or '')]
                if check(f'flags: {flag} loads its own default', bool(own),
                         'default is hoisted and shared with other flags'):
                    lit = re.search(r'#(-?\w+)', ins_[own[-1]][2] or '')
                    check(f'flags: {flag} still ships off',
                          lit is not None and int(lit.group(1), 0) == 0,
                          (ins_[own[-1]][2] or '').strip())
                layout = flag_layout(ins_, flag)
                check(f'flags: {flag} isolation matches the patch',
                      layout is not None and layout['isolate'] == (flag in hidden_isolated),
                      f'layout={layout}, declared isolated={sorted(hidden_isolated)}')

    # The hoisted-default flags. The assertions are deliberately the mirror of the block above:
    # there must be NO constant of the flag's own between its name and its call, because that
    # absence is the whole reason the isolating emission exists. If Gboard ever gives one of these
    # a dedicated constant the patch says so and fails -- a stale claim about the bytecode is worth
    # a build break, since the simple emission would then be the correct one.
    for flag, sharer in E['hidden_feature_flags_shared']:
        sites = []
        for d_ in dl:
            for _t, _af, cd_ in d_.classes():
                for desc_, _af2, co_ in d_.class_methods(cd_):
                    if not desc_.endswith('-><clinit>()V'):
                        continue
                    c_ = d_.code(co_)
                    if not c_:
                        continue
                    try:
                        ins_ = ddis.disasm(d_, c_)
                    except Exception:
                        continue
                    for i_, (_pc, mn_, a_) in enumerate(ins_):
                        if not mn_.startswith('const-string'):
                            continue
                        m_ = re.match(r"\s*v(\d+),\s*'(.*)'\s*$", a_ or '')
                        if m_ and m_.group(2) == flag:
                            sites.append((desc_, ins_, i_))
        if check(f'flags: one declaration of {flag}', len(sites) == 1, str(len(sites))):
            desc_, ins_, i_ = sites[0]
            inv = next((j for j in range(i_ + 1, min(i_ + 6, len(ins_)))
                        if flag_factory in (ins_[j][2] or '')), None)
            if check(f'flags: {flag} feeds the boolean flag factory', inv is not None):
                breg = [int(x) for x in re.findall(r'v(\d+)', ins_[inv][2].split('},')[0])][1]
                own = [j for j in range(i_ + 1, inv)
                       if ins_[j][1].startswith('const')
                       and re.match(rf"\s*v{breg},", ins_[j][2] or '')]
                check(f'flags: {flag} default is still hoisted', not own,
                      'it has its own constant now -- drop it from isolating')
                layout = flag_layout(ins_, flag)
                check(f'flags: {flag} isolation matches the patch',
                      layout is not None and layout['isolate'] == (flag in hidden_isolated),
                      f'layout={layout}, declared isolated={sorted(hidden_isolated)}')
                # The register the flag reads must be written somewhere earlier, and hold zero.
                pre = [j for j in range(0, i_)
                       if ins_[j][1].startswith('const')
                       and re.match(rf"\s*v{breg},", ins_[j][2] or '')]
                if check(f'flags: {flag} default is written before the flag name', bool(pre)):
                    lit = re.search(r'#(-?\w+)', ins_[pre[-1]][2] or '')
                    check(f'flags: {flag} still ships off',
                          lit is not None and int(lit.group(1), 0) == 0,
                          (ins_[pre[-1]][2] or '').strip())
                # Name the sibling explicitly. This is what the patch would have broken had it
                # rewritten the shared constant, so it is worth pinning by name rather than count.
                others = [ins_[j][2].split("'")[1] for j in range(0, len(ins_))
                          if ins_[j][1].startswith('const-string')
                          and j != i_ and "'" in (ins_[j][2] or '')]
                check(f'flags: {flag} shares its default with {sharer}', others == [sharer],
                      f'{desc_} now also declares {others}')
                # The override is one instruction before the call and the restore one after, so
                # both rely on the method running straight through. A branch landing on the call
                # would jump the override and the flag would quietly stay off; a branch landing on
                # the restore would leak the 1 into whatever reads the register next.
                jumps = [m for _pc, m, _a in ins_
                         if m.startswith(('if-', 'goto', 'packed-switch', 'sparse-switch'))]
                check(f'flags: {flag} sits in straight-line code', not jumps, str(sorted(set(jumps))))

    # ---- swipe up to undo autocorrect
    #
    # The patch runs inside the scrub engine's g(MotionEvent): it asks the extension whether this
    # event completes a swipe up, takes the gesture over with the call the scrub uses for its own
    # swipes, confirms the takeover took, and sends a REVERT_AUTO_CORRECTION request through the
    # handler's route. These pin what that rests on -- above all that a takeover cannot outlive its
    # gesture. The `revert:` checks below pin the receiving end in LatinIme->q.
    S_ = ('Lcom/google/android/libraries/inputmethod/motioneventhandler/scrubmove/'
          'ScrubMotionEventHandler;')
    c_, ins_ = body(dl, f'{S_}->g(Landroid/view/MotionEvent;)V')
    if check('undo-ac: the scrub engine entry point exists', ins_ is not None):
        check('undo-ac: its frame is the one the emission was measured against',
              (c_['registers'], c_['ins']) == (13, 2), f"{c_['registers']}/{c_['ins']}")
        begins = [i for i, (_pc, n_, a_) in enumerate(ins_)
                  if n_.startswith('invoke') and 'Trace;->beginSection' in (a_ or '')]
        ends = [i for i, (_pc, n_, a_) in enumerate(ins_)
                if n_.startswith('invoke') and f'{S_}->t(Landroid/view/MotionEvent;)Z' in (a_ or '')]
        check('undo-ac: it opens its trace section first, where the emission goes',
              begins[:1] == [1], str(begins))
        if check('undo-ac: it asks the end-of-pointer test exactly once, where skipped events go',
                 len(ends) == 1, str(len(ends))):
            # v0-v5 are written by the emission, which then continues into stock code at both
            # points. Dead there means nothing stock reads can see them.
            for label, at in (('insertion point', ins_[begins[0] + 1][0] if begins else None),
                              ('jump target', ins_[ends[0]][0])):
                free = set(live_free(ins_, c_['registers'], at)) if at is not None else set()
                check(f'undo-ac: v0-v5 are dead at the {label}', set(range(6)) <= free,
                      str(sorted(set(range(6)) - free)))

    # The takeover route. `p` is typed as the interface and is only ever the manager's own
    # implementation, whose fields say who owns the gesture -- how the emission confirms it took.
    route = find_instance_field(dl, S_, 'p')
    check('undo-ac: the handler carries its route to the manager, typed as the interface',
          route is not None and route.endswith(':Lqcq;'), str(route))
    check('undo-ac: the manager\'s route implements that interface',
          'Lqcq;' in (class_interfaces(dl, 'Lpgf;') or []), str(class_interfaces(dl, 'Lpgf;')))
    check('undo-ac: the route knows its manager', find_instance_field(dl, 'Lpgf;', 'b') == 'Lpgf;->b:Lpgg;',
          str(find_instance_field(dl, 'Lpgf;', 'b')))
    # The patch widens Lpgf and b to public, but adding PUBLIC to an already-private/protected
    # member would make invalid DEX. The owning manager and its owner field stay stock and must
    # already be public for the scrub handler to read them across packages.
    route_flags = class_access_flags(dl, 'Lpgf;')
    field_flags = field_access_flags(dl, 'Lpgf;->b:Lpgg;')
    check('undo-ac: route can safely be widened', route_flags is not None and
          not route_flags & 0x6, f'flags={route_flags}')
    check('undo-ac: route field can safely be widened', field_flags is not None and
          not field_flags & 0x6, f'flags={field_flags}')
    check('undo-ac: the manager records the gesture owner',
          find_instance_field(dl, 'Lpgg;', 'k') == 'Lpgg;->k:Lqcp;', str(find_instance_field(dl, 'Lpgg;', 'k')))
    manager_flags = class_access_flags(dl, 'Lpgg;')
    owner_flags = field_access_flags(dl, 'Lpgg;->k:Lqcp;')
    check('undo-ac: the gesture manager is public', manager_flags is not None and
          bool(manager_flags & 0x1), f'flags={manager_flags}')
    check('undo-ac: its owner field is public', owner_flags is not None and
          bool(owner_flags & 0x1), f'flags={owner_flags}')
    for desc in ('Lqcq;->n()V', 'Lqcq;->o(Loak;)V'):
        maf = method_access_flags(dl, desc)
        check(f'undo-ac: {desc} is a non-static interface method, as invoke-interface requires',
              maf is not None and not (maf & 0x8), f'flags={maf}')

    # Taking over only an unowned gesture is why the emission reads the owner back: a takeover that
    # silently did nothing must not be followed by an undo.
    c_, ins_ = body(dl, 'Lpgf;->n()V')
    if check('undo-ac: the takeover exists', ins_ is not None):
        reads = [a for _pc, n_, a in ins_ if n_.startswith('iget-object') and 'Lpgg;->k:' in (a or '')]
        writes = [a for _pc, n_, a in ins_ if n_.startswith('iput-object') and 'Lpgg;->k:' in (a or '')]
        check('undo-ac: it checks for an existing owner before recording itself',
              len(reads) >= 1 and len(writes) == 1, f'reads={len(reads)} writes={len(writes)}')

    # The property the whole design rests on. A takeover that outlived its gesture would route every
    # later tap to the scrub handler and the keyboard would stop typing. The dispatcher prevents it:
    # after every event it calls o(), which clears the owner on UP and CANCEL, whatever the handler
    # did with the event. If a Gboard update moves that, this must fail before anything ships.
    c_, ins_ = body(dl, 'Lpgg;->o(Landroid/view/MotionEvent;)V')
    if check('undo-ac: the owner-release step exists', ins_ is not None):
        consts = {literal_of(a) for _pc, n_, a in ins_ if n_.startswith('const/4')}
        nulls = [i for i, (_pc, n_, a) in enumerate(ins_)
                 if n_.startswith('iput-object') and 'Lpgg;->k:' in (a or '')]
        check('undo-ac: it clears the owner', len(nulls) == 1, str(len(nulls)))
        check('undo-ac: on UP (1) and CANCEL (3)', {1, 3} <= consts, str(sorted(c for c in consts if c is not None)))
    c_, ins_ = body(dl, 'Lpgg;->a(Landroid/view/MotionEvent;)V')
    if check('undo-ac: the dispatcher exists', ins_ is not None):
        calls = [a for _pc, n_, a in ins_ if n_.startswith('invoke') and 'Lpgg;->o(Landroid/view/MotionEvent;)V' in (a or '')]
        check('undo-ac: the dispatcher runs the owner-release step', len(calls) == 1, str(len(calls)))

    # The event the request builds. Existence is not the property the emission depends on: an invoke
    # of the wrong kind assembles and fails verification on a device. ACC_STATIC is 0x8.
    for desc, want_static in ((f"{B['key_data']}-><init>(IL{B['key_data_arg'][1:]}"
                               'Ljava/lang/Object;I)V', False),
                              (f"{B['ime_event']}->d({B['key_data']}){B['ime_event']}", True)):
        maf = method_access_flags(dl, desc)
        if check(f'undo-ac: {desc.split("->")[1][:28]} exists', maf is not None):
            check(f'undo-ac: {desc.split("->")[1][:28]} staticness is what the invoke assumes',
                  bool(maf & 0x8) == want_static, f'static={bool(maf & 0x8)}')

    # The request is stamped with the swipe's time, the way the scrub stamps its own events.
    check('undo-ac: the event timestamp is a public long',
          bool((field_access_flags(dl, f"{B['ime_event']}->j:J") or 0) & 0x1),
          f"flags={field_access_flags(dl, B['ime_event'] + '->j:J')}")

    # ---- the receiving end: LatinIme->p hands -10076 to the decoder
    #
    # -10045 would be a generic undo-stack step. Backspace's autocorrect revert is the decoder's,
    # and Gboard reaches it explicitly in one place: physical-keyboard delete-word builds a decoder
    # request with REVERT_AUTO_CORRECTION (-10076) and only deletes a word when that returns
    # nothing. RevertEmitter routes -10076 down delete-word's path and runs that block without the
    # fallback. These pin the block, the two seams, and the registers the copy may clobber.
    ime = 'Lcom/google/android/apps/inputmethod/libs/latin5/LatinIme;'
    qd, qc, _qf = ddis.find(f'{ime}->p(Loak;)Z', dl)
    if check('revert: the IME dispatcher exists', qc is not None):
        check('revert: its frame is the one the emission was derived against',
              (qc['registers'], qc['ins']) == (36, 2), f"{qc['registers']}/{qc['ins']}")
        qi = ddis.disasm(qd, qc)
        q_switches = verify.switch_case_targets(qd, qc, qi)
        q_handlers = verify.catch_targets(qd, qc, qi)

        def q_live(pc):
            return set(range(qc['registers'])) - set(
                live_free(qi, qc['registers'], pc, q_switches, q_handlers))

        def q_target(i):
            m = re.search(r'-> (\d+)$', qi[i][2] or '')
            return next((k for k, row in enumerate(qi) if m and row[0] == int(m.group(1))), None)

        def const16(i, value):
            return qi[i][1] == 'const/16' and re.search(rf'#{value}$', qi[i][2] or '') is not None

        targeted = {qi[t][0] for t in (q_target(i) for i, row in enumerate(qi)
                                       if row[1].startswith(('goto', 'if-'))) if t is not None}
        check('revert: no switch in p has a case for -10076', -10076 not in switch_keys(qd, qc))
        codes = [i for i in range(len(qi)) if const16(i, -10076)]
        if check('revert: -10076 is loaded once, by the physical-keyboard revert', len(codes) == 1,
                 str([qi[i][0] for i in codes])):
            i = codes[0]
            args = [f'{ime}->o:Z', f'{ime}->r:J', f'{ime}->q:I', f'{ime}->p:Z', f'{ime}->am:Lpwf;']
            shape = (i >= 8 and i + 16 < len(qi)
                     and qi[i - 8][2].endswith(f'{ime}->z:Lfxy;')
                     and qi[i - 7][2].endswith('Lfxy;->o:Z') and qi[i - 6][1] == 'if-nez'
                     and all(qi[i - 5 + k][2].endswith(f) for k, f in enumerate(args))
                     and qi[i + 1][1] == 'move-object/from16'
                     and qi[i + 2][1] == 'invoke-static/range'
                     and qi[i + 2][2].endswith('Lfyt;->d(Loak;IZJIZLpwf;)Lyrz;')
                     and qi[i + 5][2].endswith(f'{ime}->C()Lfwo;')
                     and qi[i + 7][2].endswith(f'{ime}->B()J')
                     and qi[i + 10][2].endswith('Lfwo;->j(JLyrz;Z)Lyno;')
                     and qi[i + 13][2].endswith(f"{B['ime_event']}->j:J")
                     and qi[i + 15][2].endswith(f'{ime}->F(ZJZ)V')
                     and qi[i + 16][1].startswith('goto'))
            if check('revert: the block guards, builds, decodes and applies as the emission copies it',
                     shape):
                e = invoke_regs(qi[i + 2][2])[0]
                self_reg = regs(qi[i + 1][2])[0]
                check('revert: the key code is the builder\'s second argument',
                      regs(qi[i][2])[:1] == [e + 1], qi[i][2])
                check('revert: the decoder and the update run on the `this` copy',
                      invoke_regs(qi[i + 5][2])[:1] == [self_reg]
                      and invoke_regs(qi[i + 15][2])[:1] == [self_reg])
                cont = q_target(i + 16)
                if check('revert: its continuation is an instruction', cont is not None):
                    live = q_live(qi[cont][0])
                    check('revert: the continuation reads none of the copy\'s temporaries',
                          not live & set(range(e, e + 8)), f'live={sorted(live)}')
                    check('revert: the continuation reads the `this` copy the copy sets',
                          self_reg in live and self_reg not in range(e, e + 8),
                          f'live={sorted(live)} self=v{self_reg}')

                # The delete-word test in front of it, where the revert test is inserted.
                compares = [k for k in range(max(1, i - 24), i) if const16(k, -10133)]
                if check('revert: one delete-word comparison leads into the block', len(compares) == 1,
                         str(len(compares))):
                    k = compares[0]
                    key = regs(qi[k - 1][2])[:1]
                    const_reg = regs(qi[k][2])[0]
                    check('revert: the comparison tests the key code it just read',
                          qi[k - 1][1] == 'iget' and qi[k - 1][2].endswith(f"{B['key_data']}->c:I")
                          and qi[k + 1][1] == 'if-ne' and regs(qi[k + 1][2])[:2] == key + [const_reg])
                    check('revert: then asks whether the event it builds from is physical',
                          qi[k + 2][2].endswith(f"{B['ime_event']}->k()Z")
                          and invoke_regs(qi[k + 2][2])[:1] == [e])
                    check('revert: nothing overwrites the event between the test and the block',
                          not writes_before(qi, e, qi[k][0] - 1, qi[i + 2][0] - 1))
                    check('revert: the comparison\'s constant register is dead there',
                          const_reg not in q_live(qi[k][0]), f'v{const_reg}')
                    check('revert: nothing branches to the comparison', qi[k][0] not in targeted)

        # The route: -10076 joins the handled-key list where delete-word leaves it.
        claims = [k for k, row in enumerate(qi) if row[2].endswith('Lsas;->k(I)Z')]
        if check('revert: the handled-key list ends at one sub-handler query', len(claims) == 1,
                 str(len(claims))):
            s = claims[0] - 2
            ok = (s >= 1 and qi[s][2].endswith(f'{ime}->E()Lsas;')
                  and qi[s + 1][1] == 'move-result-object' and qi[s - 1][1] == 'if-eq')
            if check('revert: a key-code test, the sub-handler fetch, then the query', ok):
                scratch = regs(qi[s + 1][2])[0]
                key = invoke_regs(qi[claims[0]][2])[1]
                handled = q_target(s - 1)
                check('revert: the last listed key is compared in the route\'s registers',
                      regs(qi[s - 1][2])[:2] == [key, scratch])
                lists = [k for k in range(s) if const16(k, -10133)]
                tests = [k for k in range(lists[0] + 1, s) if qi[k][1] == 'if-eq'
                         and regs(qi[k][2])[:2] == [key, regs(qi[lists[0]][2])[0]]] if lists else []
                check('revert: delete-word takes the same handled-key path the route joins',
                      len(lists) == 1 and len(tests) == 1 and q_target(tests[0]) == handled,
                      f'lists={len(lists)} tests={len(tests)}')
                check('revert: the route\'s scratch register is dead at the query',
                      scratch not in q_live(qi[s][0]), f'v{scratch}')
                check('revert: and dead where it jumps',
                      handled is not None and scratch not in q_live(qi[handled][0]), f'v{scratch}')
                check('revert: nothing branches to the sub-handler query', qi[s][0] not in targeted)

    # ---- long-flag holders: the shape that broke dev.6
    #
    # A static initialiser is STATIC | CONSTRUCTOR, 0x10008. A Morphe Fingerprint asking for
    # accessFlags = [STATIC] matches none of them, and dev.6 failed on a device with "Failed to
    # match the fingerprint" and no indication of which. Both long-flag rewrites now resolve their
    # holder the way forceFlagsOn always has -- by carrying the flag name, with no access flags in
    # the query at all -- and this pins the fact that made the fingerprint wrong.
    for flag in ('ad_activation_type', 'vibration_effect_min_sdk'):
        owner = find_string_holder(dl, flag)
        if not check(f'longflag: {flag} has a declaring class', owner is not None, str(owner)):
            continue
        maf = method_access_flags(dl, f'{owner}-><clinit>()V')
        check(f'longflag: {flag} sits in a STATIC|CONSTRUCTOR <clinit>, not a plain static',
              maf is not None and bool(maf & 0x8) and bool(maf & 0x10000),
              f'access flags = {hex(maf) if maf is not None else None}')
        # The resolver refuses ambiguity rather than rewriting a guess, so one holder is required.
        declaring = [cn for d_ in dl for cn, _af, cd_ in d_.classes()
                     for m_, _m2, co_ in d_.class_methods(cd_)
                     if m_.endswith('-><clinit>()V') and co_
                     and any(n_.startswith('const-string') and f"'{flag}'" in (a_ or '')
                             for _pc, n_, a_ in ddis.disasm(d_, d_.code(co_)))]
        check(f'longflag: {flag} is declared in exactly one <clinit>',
              len(declaring) == 1, str(declaring))

    # ---- rambler: the patch's own flag sets, checked against the dex
    #
    # Not a restatement of the patch's assumptions -- the forced and isolated sets are parsed out
    # of RamblerPatch.kt and every property is re-derived from the APK. Three device failures on
    # this patch were all the same shape: the Kotlin believed something about the flag layout that
    # the dex did not agree with, and nothing compared the two.
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ramble_src = os.path.join(
        repo, 'patches/src/main/kotlin/dev/jz6/flexboard/patches/features/rambler',
        'RamblerPatch.kt')
    if os.path.exists(ramble_src):
        with open(ramble_src, encoding='utf-8') as source:
            forced, isolated = declared_flag_sets(source.read())
    else:
        forced, isolated = None, None
    if check('rambler: the patch declares its flag sets readably', forced is not None):
        holders = {}
        for flag in sorted(forced):
            owner = find_string_holder(dl, flag)
            _c, hins = body(dl, f'{owner}-><clinit>()V') if owner else (None, None)
            holders[flag] = flag_layout(hins, flag) if hins else None

        for flag in sorted(forced):
            layout = holders[flag]
            if not check(f'rambler: {flag} is locatable in the dex', layout is not None):
                continue
            # Forcing a flag Gboard already ships on is refused at patch time; catch it here.
            check(f'rambler: {flag} is actually off, so forcing it means something',
                  layout['effective'] == 0, f"effective={layout['effective']}")
            # The whole point: does the dex agree with the isolating set the patch declares?
            check(f'rambler: {flag} isolation matches what its constant sharing requires',
                  layout['isolate'] == (flag in isolated),
                  f"dex says isolate={layout['isolate']}, patch says {flag in isolated}")

        check('rambler: nothing is isolated that is not forced',
              isolated <= forced, str(isolated - forced))

    # ---- offline translate
    #
    # OfflineTranslatePatch flips `offline_translate` (Lkfp;->B:Lodi;) on and locks both it and
    # `config_translate`. Verify the flag declaration's unshared straight-line shape, the SDK_INT >= 31
    # + Lkfp;->B gate in Lkfp;->fw, and SystemTranslateProvider's TranslationManager lookup.
    translate_src = os.path.join(
        repo, 'patches/src/main/kotlin/dev/jz6/flexboard/patches/features/translate',
        'OfflineTranslatePatch.kt')
    if os.path.exists(translate_src):
        with open(translate_src, encoding='utf-8') as source:
            t_forced, t_isolated = declared_flag_sets(source.read())
    else:
        t_forced, t_isolated = None, None
    if check('offline-translate: the patch declares its flag sets readably', t_forced is not None):
        for flag in sorted(t_forced):
            owner = find_string_holder(dl, flag)
            _c, hins = body(dl, f'{owner}-><clinit>()V') if owner else (None, None)
            layout = flag_layout(hins, flag) if hins else None
            if not check(f'offline-translate: {flag} is locatable in the dex', layout is not None):
                continue
            check(f'offline-translate: {flag} is actually off, so forcing it means something',
                  layout['effective'] == 0, f"effective={layout['effective']}")
            check(f'offline-translate: {flag} isolation matches what its constant sharing requires',
                  layout['isolate'] == (flag in t_isolated),
                  f"dex says isolate={layout['isolate']}, patch says {flag in t_isolated}")
            jumps = [m for _pc, m, _a in (hins or [])
                     if m.startswith(('if-', 'goto', 'packed-switch', 'sparse-switch'))]
            check(f'offline-translate: {flag} sits in straight-line code',
                  not jumps, str(sorted(set(jumps))))

        check('offline-translate: nothing is isolated that is not forced',
              t_isolated <= t_forced, str(t_isolated - t_forced))

    c_, ins_ = body(dl, 'Lkfp;->fw(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z')
    if check('offline-translate: Lkfp;->fw reader method exists', ins_ is not None):
        check('offline-translate: Lkfp;->fw checks SDK_INT >= 31',
              any(n_.startswith('sget') and 'Build$VERSION;->SDK_INT' in (a_ or '') for _pc, n_, a_ in ins_) and
              any(n_.startswith('const') and literal_of(a_) == 31 for _pc, n_, a_ in ins_))
        check('offline-translate: Lkfp;->fw reads Lkfp;->B:Lodi;',
              any(n_.startswith('sget-object') and 'Lkfp;->B:Lodi;' in (a_ or '') for _pc, n_, a_ in ins_))
        check('offline-translate: Lkfp;->fw instantiates SystemTranslateProvider and Lkeb;',
              any(n_ == 'new-instance' and 'Lcom/google/android/apps/inputmethod/libs/translate/SystemTranslateProvider;' in (a_ or '')
                  for _pc, n_, a_ in ins_) and
              any(n_ == 'new-instance' and 'Lkeb;' in (a_ or '') for _pc, n_, a_ in ins_))

    c_, ins_ = body(dl, 'Lcom/google/android/apps/inputmethod/libs/translate/SystemTranslateProvider;-><init>(Landroid/content/Context;)V')
    if check('offline-translate: SystemTranslateProvider.<init> exists', ins_ is not None):
        check('offline-translate: SystemTranslateProvider queries the translation system service',
              any(n_.startswith('const-string') and "'translation'" in (a_ or '') for _pc, n_, a_ in ins_) and
              any(n_.startswith('invoke') and 'Context;->getSystemService(Ljava/lang/String;)Ljava/lang/Object;' in (a_ or '')
                  for _pc, n_, a_ in ins_) and
              any('Landroid/view/translation/TranslationManager;' in (a_ or '') for _pc, _n, a_ in ins_))

    # ---- emoji kitchen browse
    #
    # EmojiKitchenBrowsePatch flips three shared boolean flags and two string language flags (one
    # shared, one unshared), locks `supported_languages_for_emoji_kitchen_browse` (`""` in Lqas),
    # and skips Lnxm;->b(Lwim;)V in EmojiKitchenBrowseKeyboard;->D when the supported set is empty.
    browse_src = os.path.join(
        repo, 'patches/src/main/kotlin/dev/jz6/flexboard/patches/features/emojikitchen',
        'EmojiKitchenBrowsePatch.kt')
    if os.path.exists(browse_src):
        with open(browse_src, encoding='utf-8') as source:
            browse_text = source.read()
        ek_bool_forced, ek_bool_iso = declared_flag_sets(browse_text)
        ek_str_forced, ek_str_iso = declared_string_flag_sets(browse_text)
    else:
        ek_bool_forced, ek_bool_iso = None, None
        ek_str_forced, ek_str_iso = None, None

    if check('emoji-kitchen-browse: the patch declares its boolean flag sets readably',
             ek_bool_forced is not None):
        for flag in sorted(ek_bool_forced):
            owner = find_string_holder(dl, flag)
            _c, hins = body(dl, f'{owner}-><clinit>()V') if owner else (None, None)
            layout = flag_layout(hins, flag) if hins else None
            if not check(f'emoji-kitchen-browse: {flag} is locatable in the dex', layout is not None):
                continue
            check(f'emoji-kitchen-browse: {flag} is actually off, so forcing it means something',
                  layout['effective'] == 0, f"effective={layout['effective']}")
            check(f'emoji-kitchen-browse: {flag} isolation matches what its constant sharing requires',
                  layout['isolate'] == (flag in ek_bool_iso),
                  f"dex says isolate={layout['isolate']}, patch says {flag in ek_bool_iso}")
            jumps = [m for _pc, m, _a in (hins or [])
                     if m.startswith(('if-', 'goto', 'packed-switch', 'sparse-switch'))]
            check(f'emoji-kitchen-browse: {flag} sits in straight-line code',
                  not jumps, str(sorted(set(jumps))))
        check('emoji-kitchen-browse: no boolean flag is isolated without being forced',
              ek_bool_iso <= ek_bool_forced, str(ek_bool_iso - ek_bool_forced))

    if check('emoji-kitchen-browse: the patch declares its string flag sets readably',
             ek_str_forced is not None):
        for flag, target_val in sorted(ek_str_forced.items()):
            owner = find_string_holder(dl, flag)
            _c, hins = body(dl, f'{owner}-><clinit>()V') if owner else (None, None)
            layout = string_flag_layout(hins, flag) if hins else None
            if not check(f'emoji-kitchen-browse: {flag} is locatable in the dex', layout is not None):
                continue
            check(f'emoji-kitchen-browse: {flag} differs from target {target_val!r}',
                  layout['effective'] != target_val, f"effective={layout['effective']!r}")
            check(f'emoji-kitchen-browse: {flag} isolation matches what its constant sharing requires',
                  layout['isolate'] == (flag in ek_str_iso),
                  f"dex says isolate={layout['isolate']}, patch says {flag in ek_str_iso}")
            jumps = [m for _pc, m, _a in (hins or [])
                     if m.startswith(('if-', 'goto', 'packed-switch', 'sparse-switch'))]
            check(f'emoji-kitchen-browse: {flag} sits in straight-line code',
                  not jumps, str(sorted(set(jumps))))
        check('emoji-kitchen-browse: no string flag is isolated without being forced',
              ek_str_iso <= set(ek_str_forced), str(ek_str_iso - set(ek_str_forced)))

    browse_lang_owner = find_string_holder(dl, 'supported_languages_for_emoji_kitchen_browse')
    _c, browse_lang_hins = (body(dl, f'{browse_lang_owner}-><clinit>()V')
                            if browse_lang_owner else (None, None))
    browse_lang_layout = (string_flag_layout(browse_lang_hins, 'supported_languages_for_emoji_kitchen_browse')
                          if browse_lang_hins else None)
    if check('emoji-kitchen-browse: supported_languages_for_emoji_kitchen_browse is locatable',
             browse_lang_layout is not None):
        check('emoji-kitchen-browse: stock browse language filter is empty (matches all in Lqas)',
              browse_lang_layout['effective'] == '',
              f"effective={browse_lang_layout['effective']!r}")

    builder_cls = B['emoji_picker_options_builder']
    builder_af = class_access_flags(dl, builder_cls)
    check('emoji-kitchen-browse: emoji picker builder class is public',
          builder_af is not None and bool(builder_af & 0x1), f'af={builder_af}')
    imm_chain = superclass_chain(dl, B['immutable_set'])
    check('emoji-kitchen-browse: Lwim; superclass chain reaches AbstractCollection',
          'Ljava/util/AbstractCollection;' in imm_chain, str(imm_chain))

    set_emojis_desc = f"{builder_cls}->b({B['immutable_set']})V"
    finish_emojis_desc = f"{builder_cls}->c()V"
    check('emoji-kitchen-browse: Lnxm;->b(Lwim;)V exists and is public',
          (method_access_flags(dl, set_emojis_desc) or 0) & 0x1 == 0x1, set_emojis_desc)
    check('emoji-kitchen-browse: Lnxm;->c()V exists and is public',
          (method_access_flags(dl, finish_emojis_desc) or 0) & 0x1 == 0x1, finish_emojis_desc)

    browse_d_desc = (
        f"Lcom/google/android/apps/inputmethod/libs/search/emojikitchenbrowse/"
        f"EmojiKitchenBrowseKeyboard;->D({B['immutable_set']}Ljava/lang/String;Loax;)V"
    )
    d_browse, c_browse, _ = ddis.find(browse_d_desc, dl)
    ins_browse = ddis.disasm(d_browse, c_browse) if c_browse else None
    if check('emoji-kitchen-browse: EmojiKitchenBrowseKeyboard;->D exists', ins_browse is not None):
        check('emoji-kitchen-browse: D() register count matches pin',
              c_browse['registers'] == E['browse_display_registers'],
              f"got {c_browse['registers']}")
        b_calls = [i for i, (_pc, n_, a_) in enumerate(ins_browse)
                   if n_.startswith('invoke') and set_emojis_desc in (a_ or '')]
        if check('emoji-kitchen-browse: D() calls Lnxm;->b(Lwim;)V exactly once',
                 len(b_calls) == 1, str(len(b_calls))):
            bi = b_calls[0]
            check('emoji-kitchen-browse: Lnxm;->c()V immediately follows Lnxm;->b',
                  bi + 1 < len(ins_browse) and ins_browse[bi + 1][1].startswith('invoke')
                  and finish_emojis_desc in (ins_browse[bi + 1][2] or ''),
                  str(ins_browse[bi + 1] if bi + 1 < len(ins_browse) else None))
            b_regs = invoke_regs(ins_browse[bi][2])
            check('emoji-kitchen-browse: set register fits packed invoke (<16)',
                  len(b_regs) == 2 and b_regs[1] < PACKED_INVOKE_REGISTER_LIMIT, str(b_regs))
            sw_b = verify.switch_case_targets(d_browse, c_browse, ins_browse)
            ch_b = verify.catch_targets(d_browse, c_browse, ins_browse)
            free_b = live_free(ins_browse, c_browse['registers'], ins_browse[bi][0], sw_b, ch_b)
            check('emoji-kitchen-browse: scratch register is CFG-dead at Lnxm;->b site',
                  E['browse_scratch_register'] in free_b,
                  f"v{E['browse_scratch_register']} not in {free_b}")

    c_, ins_ = body(dl, 'Ljap;->fw(Loyq;Landroid/view/inputmethod/EditorInfo;ZLjava/util/Map;Loax;)Z')
    if check('emoji-kitchen-browse: Ljap;->fw exists', ins_ is not None):
        check('emoji-kitchen-browse: Ljap;->fw checks Ljap;->q:Lqvc;',
              any(n_ == 'iget-object' and 'Ljap;->q:Lqvc;' in (a_ or '') for _pc, n_, a_ in ins_))

    c_, ins_ = body(dl, 'Lixy;->getModuleDef(Landroid/content/Context;)Lqaz;')
    if check('emoji-kitchen-browse: Lixy;->getModuleDef exists', ins_ is not None):
        check('emoji-kitchen-browse: Lixy registers IEmojiKitchenBrowseExtension with Ljba;->a',
              any('IEmojiKitchenBrowseExtension;' in (a_ or '') for _pc, _n, a_ in ins_) and
              any('Ljba;->a:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_))

    c_, ins_ = body(dl, 'Lhxf;-><clinit>()V')
    if check('emoji-kitchen-browse: Lhxf;-><clinit> exists', ins_ is not None):
        check('emoji-kitchen-browse: Lhxf;-><clinit> reads Loaq;->f:Lodi;',
              any('Loaq;->f:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_))

    c_, ins_ = body(dl, 'Lnkt;->d(Ljava/lang/String;)Loin;')
    check('emoji-kitchen-browse: TenorContentFetcher;->d exists for live mixes', ins_ is not None)
    c_, ins_ = body(dl, 'Lnkt;->f()Loin;')
    if check('emoji-kitchen-browse: TenorContentFetcher;->f exists', ins_ is not None):
        check('emoji-kitchen-browse: TenorContentFetcher;->f still throws IllegalStateException',
              any(n_ == 'new-instance' and 'Ljava/lang/IllegalStateException;' in (a_ or '')
                  for _pc, n_, a_ in ins_))

    # Browse entry gate Lniy;->g(Lnkj;Lnmw;)Loin;
    entry_gate_desc = 'Lniy;->g(Lnkj;Lnmw;)Loin;'
    c_, ins_ = body(dl, entry_gate_desc)
    if check('emoji-kitchen-browse: Lniy;->g entry gate exists', ins_ is not None):
        check('emoji-kitchen-browse: Lniy;->g is public static',
              (method_access_flags(dl, entry_gate_desc) or 0) & 0x9 == 0x9, entry_gate_desc)
        check('emoji-kitchen-browse: Lniy;->g register/ins count matches pin',
              c_['registers'] == 4 and c_['ins'] == 2, f"{c_['registers']}/{c_['ins']}")
        check('emoji-kitchen-browse: Lniy;->g opens with invoke-interface Lnkj;->i()Loin;',
              bool(ins_) and ins_[0][1] == 'invoke-interface' and
              'Lnkj;->i()Loin;' in (ins_[0][2] or ''),
              str(ins_[0] if ins_ else None))
    for pub_cls in ('Lnmw;', 'Lwbb;', 'Loin;'):
        af_ = class_access_flags(dl, pub_cls)
        check(f'emoji-kitchen-browse: {pub_cls} is public',
              af_ is not None and bool(af_ & 0x1), f'af={af_}')
    check('emoji-kitchen-browse: Lnmw;->b:Lwbb; exists and is public',
          (field_access_flags(dl, 'Lnmw;->b:Lwbb;') or 0) & 0x1 == 0x1)
    check('emoji-kitchen-browse: Lwbb;->get() exists and is public',
          (method_access_flags(dl, 'Lwbb;->get()Ljava/lang/Object;') or 0) & 0x1 == 0x1)
    check('emoji-kitchen-browse: Loin;->k(Object) exists and is public static',
          (method_access_flags(dl, 'Loin;->k(Ljava/lang/Object;)Loin;') or 0) & 0x9 == 0x9)

    mdd_owner = find_string_holder(dl, 'emoji_kitchen_mdd_data_file_group')
    _c, mdd_hins = body(dl, f'{mdd_owner}-><clinit>()V') if mdd_owner else (None, None)
    check('emoji-kitchen-browse: emoji_kitchen_mdd_data_file_group ships empty proto Ltkw;->a',
          mdd_hins is not None and
          any('Ltkw;->a:Ltkw;' in (a_ or '') for _pc, _n, a_ in mdd_hins))

    # ---- pixel theme bundle
    #
    # PixelThemeBundlePatch nops only the SDK_INT >= 36 and Build.MANUFACTURER == "Google"
    # branches in PixelBundleBroadcastReceiver->onReceive while keeping the null-action guard,
    # manifest receiver permission, and outbound PixelBundleModule (Lqli;) untouched.
    pb_on_receive = f'{PIXEL_BUNDLE_RECEIVER}->onReceive({CONTEXT}Landroid/content/Intent;)V'
    c_pb, ins_pb = body(dl, pb_on_receive)
    if check('pixel-bundle: onReceive exists', ins_pb is not None, pb_on_receive):
        pb_af = method_access_flags(dl, pb_on_receive) or 0
        check('pixel-bundle: onReceive is public non-static',
              (pb_af & 0x1) == 0x1 and not (pb_af & 0x8), f'af={hex(pb_af)}')
        check('pixel-bundle: onReceive register count matches pin',
              c_pb['registers'] == E['pixel_bundle_on_receive_registers'],
              f"got {c_pb['registers']}")
        check('pixel-bundle: onReceive has no try blocks',
              c_pb['tries_size'] == 0, f"tries={c_pb['tries_size']}")

        sdk_reads = [i for i, (_pc, n_, a_) in enumerate(ins_pb)
                     if n_ == 'sget' and 'Landroid/os/Build$VERSION;->SDK_INT:I' in (a_ or '')]
        manuf_reads = [i for i, (_pc, n_, a_) in enumerate(ins_pb)
                       if n_ == 'sget-object' and 'Landroid/os/Build;->MANUFACTURER:Ljava/lang/String;' in (a_ or '')]
        ok_reads = (
            check('pixel-bundle: one SDK_INT read in onReceive', len(sdk_reads) == 1, str(len(sdk_reads))) and
            check('pixel-bundle: one MANUFACTURER read in onReceive', len(manuf_reads) == 1, str(len(manuf_reads)))
        )
        if ok_reads and check('pixel-bundle: SDK_INT precedes MANUFACTURER', sdk_reads[0] < manuf_reads[0]):
            si, mi = sdk_reads[0], manuf_reads[0]
            sdk_reg = regs(ins_pb[si][2])[0]
            manuf_reg = regs(ins_pb[mi][2])[0]
            min_sdks = [i for i in range(si + 1, mi)
                        if ins_pb[i][1].startswith('const') and literal_of(ins_pb[i][2]) == E['pixel_bundle_min_sdk']]
            if check('pixel-bundle: one min SDK constant before MANUFACTURER', len(min_sdks) == 1, str(len(min_sdks))):
                min_sdk_reg = regs(ins_pb[min_sdks[0]][2])[0]
                sdk_branches = [i for i in range(si + 1, mi)
                                if ins_pb[i][1] == 'if-lt' and regs(ins_pb[i][2])[:2] == [sdk_reg, min_sdk_reg]]
                if check('pixel-bundle: one if-lt SDK gate branch', len(sdk_branches) == 1, str(len(sdk_branches))):
                    sb = sdk_branches[0]
                    reject_m = re.search(r'-> (\d+)$', ins_pb[sb][2] or '')
                    reject_pc = int(reject_m.group(1)) if reject_m else None
                    check('pixel-bundle: SDK gate branch targets valid pc', reject_pc is not None)
                    if check('pixel-bundle: manufacturer gate matches expected shape',
                             mi + 4 < len(ins_pb)
                             and ins_pb[mi + 1][1] == 'const-string'
                             and "'Google'" in (ins_pb[mi + 1][2] or '')
                             and 'Ljava/lang/String;->equals(Ljava/lang/Object;)Z' in (ins_pb[mi + 2][2] or '')
                             and ins_pb[mi + 3][1] == 'move-result'
                             and ins_pb[mi + 4][1] == 'if-eqz',
                             str(ins_pb[mi:mi + 5])):
                        google_reg = regs(ins_pb[mi + 1][2])[0]
                        eq_call_regs = set(invoke_regs(ins_pb[mi + 2][2]))
                        eq_reg = regs(ins_pb[mi + 3][2])[0]
                        mb_regs = regs(ins_pb[mi + 4][2])[:1]
                        mb_target_m = re.search(r'-> (\d+)$', ins_pb[mi + 4][2] or '')
                        mb_target_pc = int(mb_target_m.group(1)) if mb_target_m else None
                        check('pixel-bundle: String.equals compares MANUFACTURER and Google',
                              eq_call_regs == {manuf_reg, google_reg} and mb_regs == [eq_reg],
                              f'{eq_call_regs} vs {{{manuf_reg}, {google_reg}}}, branch={mb_regs}')
                        check('pixel-bundle: manufacturer gate shares reject target',
                              mb_target_pc == reject_pc,
                              f'{mb_target_pc} vs {reject_pc}')
                        mb = mi + 4
                        if check('pixel-bundle: null-action guard follows manufacturer gate',
                                 mb + 3 < len(ins_pb)
                                 and 'Landroid/content/Intent;->getAction()Ljava/lang/String;' in (ins_pb[mb + 1][2] or '')
                                 and ins_pb[mb + 2][1] == 'move-result-object'
                                 and ins_pb[mb + 3][1] == 'if-eqz'):
                            act_reg = regs(ins_pb[mb + 2][2])[0]
                            act_branch_regs = regs(ins_pb[mb + 3][2])[:1]
                            act_target_m = re.search(r'-> (\d+)$', ins_pb[mb + 3][2] or '')
                            act_target_pc = int(act_target_m.group(1)) if act_target_m else None
                            check('pixel-bundle: null-action guard tests getAction() and targets reject pc',
                                  act_branch_regs == [act_reg] and act_target_pc == reject_pc,
                                  f'{act_branch_regs} == [{act_reg}], {act_target_pc} == {reject_pc}')
                    reject_logs = [pc for pc, n_, a_ in ins_pb
                                   if n_ == 'const-string' and "'Rejected the broadcast. action:%s'" in (a_ or '')]
                    check('pixel-bundle: reject log sits at or after reject target',
                          len(reject_logs) == 1 and reject_pc is not None and reject_logs[0] >= reject_pc,
                          f'logs={reject_logs}, reject_pc={reject_pc}')

        for act in ('com.google.android.apps.pixel.bundle.action.THEME_ADDED',
                    'com.google.android.apps.pixel.bundle.action.THEME_REMOVED'):
            check(f'pixel-bundle: onReceive handles {act.rsplit(".", 1)[-1]}',
                  any(n_ == 'const-string' and f"'{act}'" in (a_ or '') for _pc, n_, a_ in ins_pb))
        check('pixel-bundle: onReceive touches theme and backup prefs (0x7f1409e7 / 0x7f140abe)',
              any(literal_of(a_) == 0x7f1409e7 for _pc, _n, a_ in ins_pb) and
              any(literal_of(a_) == 0x7f140abe for _pc, _n, a_ in ins_pb))
        check('pixel-bundle: onReceive calls Lpda;->a()V',
              any('Lpda;->a()V' in (a_ or '') for _pc, _n, a_ in ins_pb))
        check('pixel-bundle: onReceive calls Lmgw;->R(Lqpn;)Z',
              any(f"Lmgw;->R({B['store']})Z" in (a_ or '') for _pc, _n, a_ in ins_pb))

    check('pixel-bundle: Lpda;->a()V reset notifier exists',
          body(dl, 'Lpda;->a()V')[1] is not None)
    check('pixel-bundle: Lmgw;->R(Lqpn;)Z theme check exists',
          body(dl, f"Lmgw;->R({B['store']})Z")[1] is not None)
    _c_env, ins_env = body(dl, 'Lryv;-><clinit>()V')
    check('pixel-bundle: Lryv;-><clinit> still lists customizationbundle package',
          ins_env is not None and
          any("'com.google.android.apps.pixel.customizationbundle'" in (a_ or '')
              for _pc, _n, a_ in ins_env))

    if apk is None:
        check.skip('pixel-bundle: manifest receiver & theme preference ids verified',
                   'no APK given; pass one as the second argument to check resource ids')
    else:
        try:
            import zipfile
            import arsc
            import axml
            with zipfile.ZipFile(apk) as zf:
                table_pb = arsc.load(zf.read('resources.arsc'))
                check('pixel-bundle: 0x7f1409e7 resolves to additional_keyboard_theme',
                      str(table_pb.value(0x7f1409e7)) == 'additional_keyboard_theme',
                      f'reads {table_pb.value(0x7f1409e7)!r}')
                check('pixel-bundle: 0x7f140abe resolves to pixel_bundle_backup_theme',
                      str(table_pb.value(0x7f140abe)) == 'pixel_bundle_backup_theme',
                      f'reads {table_pb.value(0x7f140abe)!r}')
                manifest_events = list(axml.parse(zf.read('AndroidManifest.xml')))
            pb_perm = [at for _d, tag, at in manifest_events
                       if tag == 'permission' and
                       at.get('name') == 'com.google.android.inputmethod.latin.pixelbundle.RECEIVER']
            pb_recv = [at for _d, tag, at in manifest_events
                       if tag == 'receiver' and
                       at.get('name') == 'com.google.android.libraries.inputmethod.pixelbundle.PixelBundleBroadcastReceiver']
            check('pixel-bundle: manifest permission uses signature|knownSigner (0x8000002)',
                  len(pb_perm) == 1 and pb_perm[0].get('protectionLevel') == '0x8000002',
                  str(pb_perm))
            check('pixel-bundle: manifest receiver is exported and permission-gated',
                  len(pb_recv) == 1 and pb_recv[0].get('exported') == 'true' and
                  pb_recv[0].get('permission') == 'com.google.android.inputmethod.latin.pixelbundle.RECEIVER',
                  str(pb_recv))
        except Exception as exc:
            check('pixel-bundle: manifest receiver & theme preference ids verified', False,
                  f'could not read APK {apk}: {exc}')

    # ---- custom sticker tab
    #
    # CustomStickerTabPatch isolates enable_custom_sticker_tab (Livh;->b), enables custom_sticker in
    # enabled_expression_keyboard_types (Lgux;->a), locks custom_sticker_tab_locales (Livh;->c),
    # and bypasses hide_custom_sticker_tab + com.google.android.apps.pixel.creativeassistant gates
    # inside Liwz;->a (CustomStickerCorpusItemViewModel.getExpressionCorpusItem).
    cs_enable_owner = find_string_holder(dl, 'enable_custom_sticker_tab')
    _c_cs, cs_enable_ins = (body(dl, f'{cs_enable_owner}-><clinit>()V')
                            if cs_enable_owner else (None, None))
    cs_enable_layout = (flag_layout(cs_enable_ins, 'enable_custom_sticker_tab')
                        if cs_enable_ins else None)
    if check('custom-sticker: enable_custom_sticker_tab is locatable', cs_enable_layout is not None,
             str(cs_enable_owner)):
        check('custom-sticker: enable_custom_sticker_tab defaults to false',
              cs_enable_layout['effective'] == 0, f"effective={cs_enable_layout['effective']}")
        check('custom-sticker: enable_custom_sticker_tab requires isolating (shares register with loading indicator)',
              cs_enable_layout['isolate'] is True, f"isolate={cs_enable_layout['isolate']}")
        check('custom-sticker: Livh;->d (loading indicator) sits in same <clinit>',
              any(n_.startswith('const-string') and
                  string_of(a_) == 'enable_custom_sticker_tab_loading_indicator'
                  for _pc, n_, a_ in cs_enable_ins))

    cs_locales_owner = find_string_holder(dl, 'custom_sticker_tab_locales')
    _c_csl, cs_locales_ins = (body(dl, f'{cs_locales_owner}-><clinit>()V')
                              if cs_locales_owner else (None, None))
    cs_locales_layout = (string_flag_layout(cs_locales_ins, 'custom_sticker_tab_locales')
                         if cs_locales_ins else None)
    if check('custom-sticker: custom_sticker_tab_locales is locatable', cs_locales_layout is not None,
             str(cs_locales_owner)):
        check('custom-sticker: custom_sticker_tab_locales defaults to empty (all locales in Lqat)',
              cs_locales_layout['effective'] == '', f"effective={cs_locales_layout['effective']!r}")
        check('custom-sticker: custom_sticker_tab_locales owns its string constant',
              cs_locales_layout['isolate'] is False, f"isolate={cs_locales_layout['isolate']}")

    cs_types_owner = find_string_holder(dl, 'enabled_expression_keyboard_types')
    _c_cst, cs_types_ins = (body(dl, f'{cs_types_owner}-><clinit>()V')
                            if cs_types_owner else (None, None))
    cs_types_layout = (string_flag_layout(cs_types_ins, 'enabled_expression_keyboard_types')
                       if cs_types_ins else None)
    if check('custom-sticker: enabled_expression_keyboard_types is locatable', cs_types_layout is not None,
             str(cs_types_owner)):
        check('custom-sticker: enabled_expression_keyboard_types omits custom_sticker in stock',
              cs_types_layout['effective'] == 'smiley,gif_search_result,sticker_search_result,emoticon,rich_symbol',
              f"effective={cs_types_layout['effective']!r}")
        check('custom-sticker: enabled_expression_keyboard_types owns its string constant',
              cs_types_layout['isolate'] is False, f"isolate={cs_types_layout['isolate']}")

    _c_iuz, ins_iuz = body(dl, f'Liuz;->getModuleDef({CONTEXT})Lqaz;')
    if check('custom-sticker: Liuz;->getModuleDef exists', ins_iuz is not None):
        iuz_af = method_access_flags(dl, f'Liuz;->getModuleDef({CONTEXT})Lqaz;') or 0
        check('custom-sticker: Liuz;->getModuleDef is public non-static',
              (iuz_af & 0x1) == 0x1 and not (iuz_af & 0x8), f'af={hex(iuz_af)}')
        check('custom-sticker: Liuz;->getModuleDef register count matches pin',
              _c_iuz['registers'] == E['custom_sticker_module_def_registers'],
              f"got {_c_iuz['registers']}")
        check('custom-sticker: Liuz;->getModuleDef has no try blocks',
              _c_iuz['tries_size'] == 0, f"tries={_c_iuz['tries_size']}")
        check('custom-sticker: Liuz reads Livh;->b, Livh;->c, Livg;->b, Lhxe;, and corpus provider',
              any('Livh;->b:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_iuz) and
              any('Livh;->c:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_iuz) and
              any('Livg;->b:Lpwf;' in (a_ or '') for _pc, _n, a_ in ins_iuz) and
              any('Lhxe;-><init>(I)V' in (a_ or '') for _pc, _n, a_ in ins_iuz) and
              any(string_of(a_) == 'expression_corpus_selector_provider' for _pc, _n, a_ in ins_iuz))
        h_calls = [i for i, (_pc, n_, a_) in enumerate(ins_iuz)
                   if n_.startswith('invoke') and 'Lqaq;->h([Lqfh;)V' in (a_ or '')]
        if check('custom-sticker: Liuz calls Lqaq;->h([Lqfh;)V once', len(h_calls) == 1, str(h_calls)):
            hc_i = h_calls[0]
            unlocked_reads = [i for i in range(hc_i)
                              if ins_iuz[i][1] == 'sget-object' and 'Lpdf;->b:Lqfh;' in (ins_iuz[i][2] or '')]
            adult_reads = [i for i in range(hc_i)
                           if ins_iuz[i][1] == 'sget-object' and 'Lmtd;->d:Lqfh;' in (ins_iuz[i][2] or '')]
            if check('custom-sticker: Liuz reads Lpdf;->b once before Lmtd;->d once',
                     len(unlocked_reads) == 1 and len(adult_reads) == 1 and
                     unlocked_reads[0] < adult_reads[0]):
                ai = adult_reads[0]
                check('custom-sticker: Liuz stores Lmtd;->d with aput-object',
                      ai + 1 < hc_i and ins_iuz[ai + 1][1] == 'aput-object',
                      str(ins_iuz[ai + 1] if ai + 1 < len(ins_iuz) else None))

    _c_qaq_h, ins_qaq_h = body(dl, 'Lqaq;->h([Lqfh;)V')
    check('custom-sticker: Lqaq;->h deduplicates components via Lwim;->o',
          ins_qaq_h is not None and
          any('Lwim;->o([Ljava/lang/Object;)Lwim;' in (a_ or '') for _pc, _n, a_ in ins_qaq_h))
    _c_mtd, ins_mtd = body(dl, 'Lmtd;-><clinit>()V')
    check('custom-sticker: Lmtd;-><clinit> registers AdultAccount for Lmtd;->d',
          ins_mtd is not None and
          any('Lmtd;->d:Lqfh;' in (a_ or '') for _pc, _n, a_ in ins_mtd) and
          any(string_of(a_) == 'AdultAccount' for _pc, _n, a_ in ins_mtd))

    _c_hxe, ins_hxe = body(dl, 'Lhxe;->test(Ljava/lang/Object;)Z')
    check('custom-sticker: Lhxe;->test delegates to Lmlb;->y(Lmjw;)Z',
          ins_hxe is not None and
          any('Lmlb;->y(Lmjw;)Z' in (a_ or '') for _pc, _n, a_ in ins_hxe))
    _c_mlb, ins_mlb = body(dl, 'Lmlb;->y(Lmjw;)Z')
    check('custom-sticker: Lmlb;->y only excludes Lmjw;->f (VK_OVER_STYLUS)',
          ins_mlb is not None and
          any('Lmjw;->f:Lmjw;' in (a_ or '') for _pc, _n, a_ in ins_mlb))
    _c_gva, ins_gva = body(dl, 'Lgva;->a(Landroid/view/inputmethod/EditorInfo;Z)Lwhe;')
    check('custom-sticker: ExpressionCorpusManager reads Lgux;->a',
          ins_gva is not None and
          any('Lgux;->a:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_gva))
    _c_ivb, ins_ivb = body(dl, f'Livb;->fP({CONTEXT}Lqaz;)V')
    check('custom-sticker: CustomStickerTabDeprecationModule writes hide_custom_sticker_tab',
          ins_ivb is not None and
          any(string_of(a_) == 'hide_custom_sticker_tab' for _pc, _n, a_ in ins_ivb))

    cs_item_desc = f"Liwz;->a({CONTEXT}Lpya;Landroid/view/inputmethod/EditorInfo;Z)Lwad;"
    c_iwz, ins_iwz = body(dl, cs_item_desc)
    if check('custom-sticker: Liwz;->a exists', ins_iwz is not None, cs_item_desc):
        iwz_af = method_access_flags(dl, cs_item_desc) or 0
        check('custom-sticker: Liwz;->a is public non-static',
              (iwz_af & 0x1) == 0x1 and not (iwz_af & 0x8), f'af={hex(iwz_af)}')
        check('custom-sticker: Liwz;->a register count matches pin',
              c_iwz['registers'] == E['custom_sticker_corpus_registers'],
              f"got {c_iwz['registers']}")
        check('custom-sticker: Liwz;->a try count matches pin',
              c_iwz['tries_size'] == E['custom_sticker_corpus_tries'],
              f"tries={c_iwz['tries_size']}")

        hide_strs = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                     if n_ == 'const-string' and string_of(a_) == 'hide_custom_sticker_tab']
        pkg_strs = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                    if n_ == 'const-string' and
                    string_of(a_) == 'com.google.android.apps.pixel.creativeassistant']
        stub_strs = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                     if n_ == 'const-string' and string_of(a_) == 'stub']
        log_strs = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                    if n_ == 'const-string' and
                    string_of(a_) == 'Mythweaver is not available for custom stickers: %s']
        ok_strs = (
            check('custom-sticker: one hide_custom_sticker_tab literal in Liwz;->a',
                  len(hide_strs) == 1, str(len(hide_strs))) and
            check('custom-sticker: one creativeassistant literal in Liwz;->a',
                  len(pkg_strs) == 1, str(len(pkg_strs))) and
            check('custom-sticker: one stub literal in Liwz;->a',
                  len(stub_strs) == 1, str(len(stub_strs))) and
            check('custom-sticker: one Mythweaver unavailable log in Liwz;->a',
                  len(log_strs) == 1, str(len(log_strs)))
        )
        if ok_strs and check('custom-sticker: Liwz;->a gates appear in expected order',
                             hide_strs[0] < pkg_strs[0] < stub_strs[0]):
            hide_i, pkg_i, stub_i = hide_strs[0], pkg_strs[0], stub_strs[0]
            pref_read = f"{B['store']}->am(Ljava/lang/String;ZZ)Z"
            pref_calls = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                          if n_.startswith('invoke') and pref_read in (a_ or '')]
            if check('custom-sticker: one Lqpn;->am deprecation read in Liwz;->a',
                     len(pref_calls) == 1 and hide_i < pref_calls[0] < pkg_i, str(pref_calls)):
                hc = pref_calls[0]
                if check('custom-sticker: deprecation call stores move-result in <16 register',
                         hc + 1 < len(ins_iwz) and ins_iwz[hc + 1][1] == 'move-result' and
                         regs(ins_iwz[hc + 1][2])[0] < PACKED_INVOKE_REGISTER_LIMIT):
                    hide_reg = regs(ins_iwz[hc + 1][2])[0]
                    hide_branches = [i for i in range(hc + 2, pkg_i)
                                     if ins_iwz[i][1] == 'if-eqz' and
                                     regs(ins_iwz[i][2])[:1] == [hide_reg]]
                    check('custom-sticker: one if-eqz on deprecation result',
                          len(hide_branches) == 1, str(hide_branches))
                    insert_pc = ins_iwz[hc + 2][0]
                    branch_to_insert = [
                        i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                        if (n_.startswith('if-') or n_.startswith('goto')) and
                        re.search(rf'-> {insert_pc}$', a_ or '')
                    ]
                    check('custom-sticker: nothing branches immediately after deprecation move-result',
                          not branch_to_insert, str(branch_to_insert))

            avail_consts = [i for i in range(pkg_i + 1, stub_i)
                            if ins_iwz[i][1].startswith('const') and
                            literal_of(ins_iwz[i][2]) == E['custom_sticker_available_status']]
            if check('custom-sticker: one available status const (#3) before stub check',
                     len(avail_consts) == 1, str(avail_consts)):
                ac = avail_consts[0]
                avail_reg = regs(ins_iwz[ac][2])[0]
                if check('custom-sticker: absent versionName branch matches expected shape',
                         ac + 3 < stub_i and avail_reg < PACKED_INVOKE_REGISTER_LIMIT and
                         ins_iwz[ac + 1][1] == 'if-nez' and
                         ins_iwz[ac + 2][1] == 'move' and
                         ins_iwz[ac + 3][1].startswith('goto')):
                    status_reg = regs(ins_iwz[ac + 1][2])[0]
                    check('custom-sticker: absent move writes distinct <16 status register',
                          status_reg < PACKED_INVOKE_REGISTER_LIMIT and status_reg != avail_reg and
                          regs(ins_iwz[ac + 2][2])[:1] == [status_reg])
                    target_m = re.search(r'-> (\d+)$', ins_iwz[ac + 3][2] or '')
                    status_pc = int(target_m.group(1)) if target_m else None
                    status_idx = next((i for i, (pc_, _n, _a) in enumerate(ins_iwz)
                                       if pc_ == status_pc), None)

                    stub_calls = [i for i, (_pc, n_, a_) in enumerate(ins_iwz)
                                  if n_.startswith('invoke') and
                                  'Lacao;->x(Ljava/lang/String;Ljava/lang/String;Z)Z' in (a_ or '')]
                    if check('custom-sticker: one Lacao;->x stub check in Liwz;->a',
                             len(stub_calls) == 1 and status_idx is not None and
                             stub_i < stub_calls[0] + 4 < status_idx, str(stub_calls)):
                        sc = stub_calls[0]
                        stub_target_m = re.search(r'-> (\d+)$', ins_iwz[sc + 4][2] or '')
                        stub_target_pc = int(stub_target_m.group(1)) if stub_target_m else None
                        check('custom-sticker: stub branch assigns 1 and joins status check',
                              ins_iwz[sc + 1][1] == 'move-result' and
                              regs(ins_iwz[sc + 1][2])[0] == status_reg and
                              ins_iwz[sc + 2][1] == 'if-eqz' and
                              regs(ins_iwz[sc + 2][2])[0] == status_reg and
                              ins_iwz[sc + 3][1] == 'const/4' and
                              regs(ins_iwz[sc + 3][2])[0] == status_reg and
                              literal_of(ins_iwz[sc + 3][2]) == 1 and
                              ins_iwz[sc + 4][1].startswith('goto') and
                              stub_target_pc == status_pc)
                        check('custom-sticker: status gate compares status and available registers with if-eq',
                              ins_iwz[status_idx][1] == 'if-eq' and
                              set(regs(ins_iwz[status_idx][2])[:2]) == {status_reg, avail_reg})

    _c_shg, ins_shg = body(dl, 'Lshg;->b(Ljava/lang/Object;)Ljava/lang/Object;')
    check('custom-sticker: Lshg;->b keeps Livm -> Livo local sticker fallback',
          ins_shg is not None and
          any('Livm;' in (a_ or '') for _pc, _n, a_ in ins_shg) and
          any('Livo;' in (a_ or '') for _pc, _n, a_ in ins_shg))
    _c_hlq, ins_hlq = body(dl, 'Lhlq;->onClick(Landroid/view/View;)V')
    check('custom-sticker: Lhlq;->onClick routes ExternalStickerListActivity via Lpdw;->a',
          ins_hlq is not None and
          any('Livg;->c:Ljava/lang/String;' in (a_ or '') for _pc, _n, a_ in ins_hlq) and
          any(f'Lpdw;->a({CONTEXT}Landroid/content/Intent;Landroid/os/Bundle;)Z' in (a_ or '')
              for _pc, _n, a_ in ins_hlq))

    if apk is None:
        check.skip('custom-sticker: resource strings, attr, and keyboard def verified',
                   'no APK given; pass one as the second argument to check resource ids')
    else:
        try:
            import zipfile
            import arsc
            with zipfile.ZipFile(apk) as zf:
                table_cs = arsc.load(zf.read('resources.arsc'))
                check('custom-sticker: 0x7f14026f resolves to Custom stickers',
                      str(table_cs.value(0x7f14026f)) == 'Custom stickers',
                      f'reads {table_cs.value(0x7f14026f)!r}')
                check('custom-sticker: 0x7f14026a resolves to Try creating images in Gemini',
                      str(table_cs.value(0x7f14026a)) == 'Try creating images in Gemini',
                      f'reads {table_cs.value(0x7f14026a)!r}')
                check('custom-sticker: 0x7f1404fe resolves to Something went wrong',
                      str(table_cs.value(0x7f1404fe)) == 'Something went wrong',
                      f'reads {table_cs.value(0x7f1404fe)!r}')
                check('custom-sticker: 0x7f0400a4 keyboard theme attr exists in ARSC',
                      table_cs.name(0x7f0400a4) is not None,
                      f'name={table_cs.name(0x7f0400a4)!r}')
                kbd_xml = str(table_cs.value(0x7f170035))
                check('custom-sticker: 0x7f170035 resolves to bundled keyboard XML',
                      kbd_xml.endswith('.xml') and kbd_xml in zf.namelist(),
                      f'kbd_xml={kbd_xml!r}')
        except Exception as exc:
            check('custom-sticker: resource strings, attr, and keyboard def verified', False,
                  f'could not read APK {apk}: {exc}')

    # ---- smart dictation & speech enhancement
    #
    # SmartDictationPatch unlocks consolidated in-process Smart Dictation (NgaExtension + S3
    # fallback, skipping the missing dictation_feature_split via Lsbr;->O) and removes the
    # PIXEL_2025_EXPERIENCE device check from Lvbx;->e()Lsxh; while leaving com.google.android.tts
    # and com.google.android.aicore version checks intact.
    sd_src = os.path.join(os.path.dirname(__file__), '..', '..', 'patches', 'src', 'main',
                          'kotlin', 'dev', 'jz6', 'flexboard', 'patches', 'features',
                          'smartdictation', 'SmartDictationPatch.kt')
    if os.path.exists(sd_src):
        with open(sd_src, encoding='utf-8') as source:
            sd_calls = declared_flag_calls(source.read())
    else:
        sd_calls = []
    check('smart-dictation: SmartDictationPatch has one forceFlagsOn call', len(sd_calls) == 1,
          f'{len(sd_calls)} forceFlagsOn calls')
    if sd_calls:
        sd_forced, sd_isolated = sd_calls[0]
        check('smart-dictation: forced flags match pin',
              sd_forced == set(E['smart_dictation_flags']),
              f'got {sorted(sd_forced)}')
        check('smart-dictation: all forced boolean flags are isolated',
              sd_isolated == sd_forced,
              f'unisolated={sorted(sd_forced - sd_isolated)}')

    holder_cache = {}
    for flag in E['smart_dictation_flags']:
        owner = find_string_holder(dl, flag)
        if owner and owner not in holder_cache:
            _ch, holder_cache[owner] = body(dl, f'{owner}-><clinit>()V')
        hins = holder_cache.get(owner)
        layout = flag_layout(hins, flag) if hins else None
        if check(f'smart-dictation: {flag} is locatable', layout is not None, str(owner)):
            check(f'smart-dictation: {flag} defaults to false',
                  layout['effective'] == 0, f"effective={layout['effective']}")
            check(f'smart-dictation: {flag} requires isolating',
                  layout['isolate'] is True, f"isolate={layout['isolate']}")

    lsbr_owner = find_string_holder(dl, 'asr_enhancement_policy')
    if lsbr_owner and lsbr_owner not in holder_cache:
        _cl, holder_cache[lsbr_owner] = body(dl, f'{lsbr_owner}-><clinit>()V')
    lsbr_ins = holder_cache.get(lsbr_owner)
    if check('smart-dictation: asr_enhancement_policy is locatable', lsbr_ins is not None, str(lsbr_owner)):
        pol_idx = next((i for i, (_pc, n_, a_) in enumerate(lsbr_ins)
                        if n_.startswith('const-string') and string_of(a_) == 'asr_enhancement_policy'),
                       None)
        if check('smart-dictation: asr_enhancement_policy literal appears in <clinit>',
                 pol_idx is not None and pol_idx >= 2 and pol_idx + 2 < len(lsbr_ins)):
            name_reg = regs(lsbr_ins[pol_idx][2])[:1]
            call_a = lsbr_ins[pol_idx + 2][2] or ''
            long_factory = f"{B['flag_store']}->c(Ljava/lang/String;J)Lodi;"
            check('smart-dictation: Luxo;->a.e precedes asr_enhancement_policy',
                  lsbr_ins[pol_idx - 2][1] == 'sget-object' and
                  'Luxo;->a:Luxo;' in (lsbr_ins[pol_idx - 2][2] or '') and
                  lsbr_ins[pol_idx - 1][1] == 'iget' and
                  'Luxo;->e:I' in (lsbr_ins[pol_idx - 1][2] or ''))
            if check('smart-dictation: int-to-long feeds Lodl;->c at pol_idx + 2',
                     lsbr_ins[pol_idx + 1][1] == 'unop81' and
                     lsbr_ins[pol_idx + 2][1].startswith('invoke-static') and
                     long_factory in call_a and
                     invoke_regs(call_a)[:1] == name_reg):
                low_reg = invoke_regs(call_a)[1]
                check('smart-dictation: int-to-long writes low_reg < 256',
                      regs(lsbr_ins[pol_idx + 1][2])[:1] == [low_reg] and low_reg < 256)
                pair = {low_reg, low_reg + 1}

                def writes_pair(j):
                    n_, a_ = lsbr_ins[j][1:]
                    ops = regs(a_)
                    _es, wd = wide_pairs(n_, ops)
                    return (not n_.startswith(READS_FIRST_OPERAND) and bool(ops) and ops[0] in pair) or bool(set(wd) & pair)

                def reads_pair(j):
                    n_, a_ = lsbr_ins[j][1:]
                    ops = invoke_regs(a_ or '') if n_.startswith('invoke') else (
                        regs(a_ or '') if n_.startswith(READS_FIRST_OPERAND) else regs(a_ or '')[1:]
                    )
                    es, _wd = wide_pairs(n_, ops)
                    return bool((set(ops) | set(es)) & pair)

                nxt_w = next((j for j in range(pol_idx + 3, len(lsbr_ins)) if writes_pair(j)), len(lsbr_ins))
                later_r = [j for j in range(pol_idx + 3, nxt_w) if reads_pair(j)]
                check('smart-dictation: asr_enhancement_policy long pair is not read before overwrite',
                      not later_r, str(later_r))

    se_eval_desc = 'Lvbx;->e()Lsxh;'
    c_vbx, ins_vbx = body(dl, se_eval_desc)
    if check('smart-dictation: Lvbx;->e()Lsxh; exists', ins_vbx is not None, se_eval_desc):
        vbx_af = method_access_flags(dl, se_eval_desc) or 0
        check('smart-dictation: Lvbx;->e()Lsxh; is public non-static',
              (vbx_af & 0x1) == 0x1 and not (vbx_af & 0x8), f'af={hex(vbx_af)}')
        check('smart-dictation: Lvbx;->e()Lsxh; register count matches pin',
              c_vbx['registers'] == E['speech_enhancement_eval_registers'],
              f"got {c_vbx['registers']}")
        check('smart-dictation: Lvbx;->e()Lsxh; has no try blocks',
              c_vbx['tries_size'] == 0, f"tries={c_vbx['tries_size']}")
        if check('smart-dictation: Lvbx;->e() opens with Lvbx;->f via Lwbb;->get() and Boolean.booleanValue()',
                 len(ins_vbx) > 6 and
                 ins_vbx[0][1] == 'iget-object' and
                 'Lvbx;->f:Ljava/lang/Object;' in (ins_vbx[0][2] or '')):
            sup_calls = [i for i in range(6)
                         if ins_vbx[i][1].startswith('invoke') and
                         'Lwbb;->get()Ljava/lang/Object;' in (ins_vbx[i][2] or '')]
            if check('smart-dictation: one Lwbb;->get() in opening of Lvbx;->e()',
                     len(sup_calls) == 1, str(sup_calls)):
                sc_i = sup_calls[0]
                if check('smart-dictation: boolean unboxing sequence matches',
                         sc_i + 4 < len(ins_vbx) and
                         ins_vbx[sc_i + 1][1] == 'move-result-object' and
                         ins_vbx[sc_i + 2][1] == 'check-cast' and
                         'Ljava/lang/Boolean;' in (ins_vbx[sc_i + 2][2] or '') and
                         ins_vbx[sc_i + 3][1].startswith('invoke') and
                         'Ljava/lang/Boolean;->booleanValue()Z' in (ins_vbx[sc_i + 3][2] or '') and
                         ins_vbx[sc_i + 4][1] == 'move-result'):
                    mv_i = sc_i + 4
                    flag_reg = regs(ins_vbx[mv_i][2])[0]
                    check('smart-dictation: PIXEL_2025_EXPERIENCE flagReg < 16',
                          flag_reg < PACKED_INVOKE_REGISTER_LIMIT, f'v{flag_reg}')
                    brs = [i for i in range(mv_i + 1, min(mv_i + 4, len(ins_vbx)))
                           if ins_vbx[i][1] == 'if-eqz' and regs(ins_vbx[i][2])[:1] == [flag_reg]]
                    if check('smart-dictation: one if-eqz on PIXEL_2025_EXPERIENCE result',
                             len(brs) == 1, str(brs)):
                        br_i = brs[0]
                        target_m = re.search(r'-> (\d+)$', ins_vbx[br_i][2] or '')
                        rej_pc = int(target_m.group(1)) if target_m else None
                        rej_i = next((i for i, (pc_, _n, _a) in enumerate(ins_vbx) if pc_ == rej_pc), None)
                        check('smart-dictation: if-eqz target emits Lsxf;->c unsupported device reason',
                              rej_i is not None and
                              any(string_of(a_) == 'Speech enhancement is disabled because device model is not supported [SD]'
                                  for _pc, _n, a_ in ins_vbx[rej_i:]) and
                              any('Lsxf;->c:Lsxf;' in (a_ or '') for _pc, _n, a_ in ins_vbx[rej_i:]))
                    insert_pc = ins_vbx[mv_i + 1][0]
                    landing = [i for i, (_pc, n_, a_) in enumerate(ins_vbx)
                               if (n_.startswith('if-') or n_.startswith('goto')) and
                               re.search(rf'-> {insert_pc}$', a_ or '')]
                    check('smart-dictation: nothing branches immediately after PIXEL_2025_EXPERIENCE move-result',
                          not landing, str(landing))
        check('smart-dictation: Lvbx;->e() preserves com.google.android.tts and com.google.android.aicore gates',
              any(string_of(a_) == 'com.google.android.tts' for _pc, _n, a_ in ins_vbx) and
              any(string_of(a_) == 'com.google.android.aicore' for _pc, _n, a_ in ins_vbx))

    _c_rhf, ins_rhf = body(dl, 'Lrhf;->get()Ljava/lang/Object;')
    check('smart-dictation: Lrhf;->get() still evaluates PIXEL_2025_EXPERIENCE',
          ins_rhf is not None and
          any(string_of(a_) == 'com.google.android.feature.PIXEL_2025_EXPERIENCE'
              for _pc, _n, a_ in ins_rhf))
    _c_vbxi, ins_vbxi = body(dl, f'Lvbx;-><init>({CONTEXT}Lsxg;)V')
    check('smart-dictation: Lvbx;-><init> wires Lrhf into Lvbx;->f',
          ins_vbxi is not None and
          any('Lrhf;-><init>' in (a_ or '') for _pc, _n, a_ in ins_vbxi) and
          any('Lvbx;->f:Ljava/lang/Object;' in (a_ or '') for _pc, _n, a_ in ins_vbxi))

    _c_imv, ins_imv = body(dl, 'Limv;->a()Leqh;')
    check('smart-dictation: Limv;->a propagates Lsbr;->O into Leqh;->H/I/J',
          ins_imv is not None and
          any('Lsbr;->O:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_imv) and
          any('Leqh;->H:Z' in (a_ or '') for _pc, _n, a_ in ins_imv) and
          any('Leqh;->I:Z' in (a_ or '') for _pc, _n, a_ in ins_imv) and
          any('Leqh;->J:Z' in (a_ or '') for _pc, _n, a_ in ins_imv))
    _c_smzj, ins_smzj = body(dl, 'Lsmz;->j(Leqh;Labxm;)Ljava/lang/Object;')
    check('smart-dictation: Lsmz;->j guards Lsmi;->a() with Leqh;->H:Z',
          ins_smzj is not None and
          any('Leqh;->H:Z' in (a_ or '') for _pc, _n, a_ in ins_smzj) and
          any('Lsmi;->a()Z' in (a_ or '') for _pc, _n, a_ in ins_smzj))
    _c_smzi, ins_smzi = body(dl, 'Lsmz;->i(Leqh;Ljava/util/Locale;ZLkql;Lksm;Labxm;)Ljava/lang/Object;')
    check('smart-dictation: Lsmz;->i checks Lsbr;->M via Ltqb;->o(Z)I',
          ins_smzi is not None and
          any('Lsbr;->M:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_smzi) and
          any('Ltqb;->o(Z)I' in (a_ or '') for _pc, _n, a_ in ins_smzi))
    _c_ezt, ins_ezt = body(dl, f'Lezt;->d({CONTEXT}Lqvk;)V')
    check('smart-dictation: Lezt;->d gates AVT and auto-punctuation settings on Lsbr;->R',
          ins_ezt is not None and
          any('Lsbr;->R:Lodi;' in (a_ or '') for _pc, _n, a_ in ins_ezt) and
          any(literal_of(a_) == 0x7f14092b for _pc, n_, a_ in ins_ezt if n_.startswith('const')) and
          any(literal_of(a_) == 0x7f14092c for _pc, n_, a_ in ins_ezt if n_.startswith('const')))

    if apk is None:
        check.skip('smart-dictation: voice preference resource strings verified',
                   'no APK given; pass one as the second argument to check resource ids')
    else:
        try:
            import zipfile
            import arsc
            with zipfile.ZipFile(apk) as zf:
                table_sd = arsc.load(zf.read('resources.arsc'))
                for rid, expected_val in (
                    (0x7f14092b, 'enable_enhanced_voice_typing'),
                    (0x7f14092c, 'enable_enhanced_voice_typing_auto_punctuation'),
                    (0x7f14092e, 'enable_enhanced_voice_typing_speech_enhancement'),
                    (0x7f140961, 'enable_voice_input'),
                ):
                    check(f'smart-dictation: {hex(rid)} resolves to {expected_val}',
                          str(table_sd.value(rid)) == expected_val,
                          f'reads {table_sd.value(rid)!r}')
        except Exception as exc:
            check('smart-dictation: voice preference resource strings verified', False,
                  f'could not read APK {apk}: {exc}')

    # ---- writing tools (server-backed v2 / GenAiGrpcClient)
    #
    # WritingToolsPatch enables Gboard's server-backed Writing Tools (Proofread, Rewrite styles,
    # and Writing Tools v2 open prompt via GBOARD_SERVER / GenAiGrpcClient) without enabling
    # on-device AICore / SAPI inference.
    wt_src = os.path.join(os.path.dirname(__file__), '..', '..', 'patches', 'src', 'main',
                          'kotlin', 'dev', 'jz6', 'flexboard', 'patches', 'features',
                          'writingtools', 'WritingToolsPatch.kt')
    if os.path.exists(wt_src):
        with open(wt_src, encoding='utf-8') as source:
            wt_text = source.read()
        wt_calls = declared_flag_calls(wt_text)
        wt_str_calls = declared_string_flag_calls(wt_text)
    else:
        wt_calls = []
        wt_str_calls = []

    check('writing-tools: WritingToolsPatch has one forceFlagsOn call', len(wt_calls) == 1,
          f'{len(wt_calls)} forceFlagsOn calls')
    if wt_calls:
        wt_forced, wt_isolated = wt_calls[0]
        expected_wt_forced = (
            set(E['writing_tools_isolated_flags']) | set(E['writing_tools_release_off_flags'])
        )
        check('writing-tools: forced boolean flags match pin',
              wt_forced == expected_wt_forced,
              f'got {sorted(wt_forced)}')
        check('writing-tools: isolated boolean flags match pin',
              wt_isolated == set(E['writing_tools_isolated_flags']),
              f'got {sorted(wt_isolated)}')

    check('writing-tools: WritingToolsPatch has one forceStringFlags call', len(wt_str_calls) == 1,
          f'{len(wt_str_calls)} forceStringFlags calls')
    if wt_str_calls:
        wt_str_map, wt_str_isolated = wt_str_calls[0]
        check('writing-tools: string flag call targets writing_helper_supported_language_tags -> *',
              wt_str_map == {'writing_helper_supported_language_tags': '*'},
              f'got {wt_str_map}')
        check('writing-tools: string flag is not isolated',
              not wt_str_isolated,
              f'isolated={sorted(wt_str_isolated)}')

    for flag in E['writing_tools_release_off_flags']:
        owner = find_string_holder(dl, flag)
        if owner and owner not in holder_cache:
            _ch, holder_cache[owner] = body(dl, f'{owner}-><clinit>()V')
        hins = holder_cache.get(owner)
        if check(f'writing-tools: {flag} holder is locatable', hins is not None, str(owner)):
            idx = next((i for i, (_pc, n_, a_) in enumerate(hins)
                        if n_.startswith('const-string') and string_of(a_) == flag), None)
            if check(f'writing-tools: {flag} literal appears in <clinit>', idx is not None):
                rel_factory = f"{B['flag_store']}->m(Ljava/lang/String;Z)Lodi;"
                name_reg = regs(hins[idx][2])[:1]
                call_i = next((j for j in range(idx + 1, min(idx + 6, len(hins)))
                               if hins[j][1].startswith('invoke-static') and
                               rel_factory in (hins[j][2] or '') and
                               invoke_regs(hins[j][2])[:1] == name_reg), None)
                if check(f'writing-tools: {flag} uses release-off factory Lodl;->m',
                         call_i is not None):
                    bool_reg = invoke_regs(hins[call_i][2])[1]
                    const_i = next((j for j in range(call_i - 1, -1, -1)
                                    if not hins[j][1].startswith(READS_FIRST_OPERAND) and
                                    regs(hins[j][2])[:1] == [bool_reg]), None)
                    check(f'writing-tools: {flag} passes allowOverride=1 to Lodl;->m',
                          const_i is not None and
                          hins[const_i][1].startswith('const') and
                          not hins[const_i][1].startswith('const-wide') and
                          literal_of(hins[const_i][2]) == 1)

    for flag in E['writing_tools_isolated_flags']:
        owner = find_string_holder(dl, flag)
        if owner and owner not in holder_cache:
            _ch, holder_cache[owner] = body(dl, f'{owner}-><clinit>()V')
        hins = holder_cache.get(owner)
        layout = flag_layout(hins, flag) if hins else None
        if check(f'writing-tools: {flag} is locatable', layout is not None, str(owner)):
            check(f'writing-tools: {flag} defaults to false',
                  layout['effective'] == 0, f"effective={layout['effective']}")
            check(f'writing-tools: {flag} requires isolating',
                  layout['isolate'] is True, f"isolate={layout['isolate']}")

    wt_lang_owner = find_string_holder(dl, 'writing_helper_supported_language_tags')
    if wt_lang_owner and wt_lang_owner not in holder_cache:
        _ch, holder_cache[wt_lang_owner] = body(dl, f'{wt_lang_owner}-><clinit>()V')
    wt_lang_ins = holder_cache.get(wt_lang_owner)
    wt_lang_layout = (string_flag_layout(wt_lang_ins, 'writing_helper_supported_language_tags')
                      if wt_lang_ins else None)
    if check('writing-tools: writing_helper_supported_language_tags is locatable',
             wt_lang_layout is not None, str(wt_lang_owner)):
        check('writing-tools: writing_helper_supported_language_tags defaults to en-US',
              wt_lang_layout['effective'] == 'en-US',
              f"effective={wt_lang_layout['effective']!r}")
        check('writing-tools: writing_helper_supported_language_tags does not require isolating',
              wt_lang_layout['isolate'] is False,
              f"isolate={wt_lang_layout['isolate']}")

    wt_backend_owner = find_string_holder(dl, 'writing_tools_v2_backend_type')
    if wt_backend_owner and wt_backend_owner not in holder_cache:
        _ch, holder_cache[wt_backend_owner] = body(dl, f'{wt_backend_owner}-><clinit>()V')
    wt_backend_ins = holder_cache.get(wt_backend_owner)
    if check('writing-tools: writing_tools_v2_backend_type is locatable',
             wt_backend_ins is not None, str(wt_backend_owner)):
        b_idx = next((i for i, (_pc, n_, a_) in enumerate(wt_backend_ins)
                      if n_.startswith('const-string') and
                      string_of(a_) == 'writing_tools_v2_backend_type'), None)
        long_factory = f"{B['flag_store']}->c(Ljava/lang/String;J)Lodi;"
        b_call = next((j for j in range((b_idx or 0) + 1, min((b_idx or 0) + 6, len(wt_backend_ins)))
                       if b_idx is not None and
                       wt_backend_ins[j][1].startswith('invoke-static') and
                       long_factory in (wt_backend_ins[j][2] or '')), None)
        if check('writing-tools: writing_tools_v2_backend_type calls Lodl;->c', b_call is not None):
            low_reg = invoke_regs(wt_backend_ins[b_call][2])[1]
            pair = {low_reg, low_reg + 1}
            const_j = next((j for j in range(b_call - 1, -1, -1)
                            if (not wt_backend_ins[j][1].startswith(READS_FIRST_OPERAND) and
                                regs(wt_backend_ins[j][2])[:1] in ([low_reg], [low_reg + 1])) or
                            bool(set(wide_pairs(wt_backend_ins[j][1], regs(wt_backend_ins[j][2]))[1]) & pair)),
                           None)
            check('writing-tools: writing_tools_v2_backend_type defaults to 1L (GBOARD_SERVER)',
                  const_j is not None and
                  wt_backend_ins[const_j][1].startswith('const-wide') and
                  literal_of(wt_backend_ins[const_j][2]) == 1,
                  str(wt_backend_ins[const_j] if const_j is not None else None))

    for flag in E['writing_tools_locked_stock_false_flags']:
        owner = find_string_holder(dl, flag)
        if owner and owner not in holder_cache:
            _ch, holder_cache[owner] = body(dl, f'{owner}-><clinit>()V')
        hins = holder_cache.get(owner)
        layout = flag_layout(hins, flag) if hins else None
        if check(f'writing-tools: stock-false flag {flag} is locatable', layout is not None, str(owner)):
            check(f'writing-tools: {flag} still ships disabled in DEFAULT',
                  layout['effective'] == 0, f"effective={layout['effective']}")

    # ---- modern keypress haptics
    #
    # Gboard has both vibration paths compiled in and picks between them in Lpoj;->k. The primitive
    # arm is unreachable because a minimum-SDK flag ships as 1024, which is a disabled feature
    # written as a number. Pinned in full: the fake ceiling, the real floor beside it, and the
    # hardware check the patch deliberately leaves in place.
    c_, ins_ = body(dl, 'Lpoj;->k(Landroid/os/Vibrator;)Z')
    if check('haptics: the primitive gate exists', ins_ is not None):
        sdk = [i for i, (_pc, n_, a_) in enumerate(ins_)
               if n_.startswith('sget') and 'Build$VERSION;->SDK_INT' in (a_ or '')]
        check('haptics: it reads SDK_INT twice, for the real floor and the flag',
              len(sdk) == 2, str(len(sdk)))
        floor = [literal_of(a_) for _pc, n_, a_ in ins_
                 if n_.startswith('const') and literal_of(a_) == 30]
        check('haptics: the hard floor is still API 30, the level the primitive API needs',
              len(floor) == 1, str(len(floor)))
        check('haptics: a long flag is compared against it',
              any('Long' in (a_ or '') for _pc, _n, a_ in ins_) and
              any(n_.startswith('cmp-long') for _pc, n_, _a in ins_))
        # areAllEffectsSupported. Left alone by the patch on purpose: it is the device saying no.
        check('haptics: the hardware capability check is still in the gate',
              any('Vibrator' in (a_ or '') and n_.startswith('invoke') for _pc, n_, a_ in ins_))

    holder = find_string_holder(dl, 'vibration_effect_min_sdk')
    if check('haptics: the minimum-SDK flag is declared', holder is not None, str(holder)):
        c_, ins_ = body(dl, f'{holder}-><clinit>()V')
        i_ = next((i for i, (_pc, n_, a_) in enumerate(ins_ or [])
                   if n_.startswith('const-string') and "'vibration_effect_min_sdk'" in (a_ or '')),
                  None)
        if check('haptics: its declaration is locatable', i_ is not None):
            wide = next((j for j in range(i_ + 1, min(i_ + 5, len(ins_)))
                         if ins_[j][1].startswith('const-wide')), None)
            if check('haptics: it is declared as a long', wide is not None):
                check('haptics: it still ships the impossible 1024 the patch replaces',
                      literal_of(ins_[wide][2]) == 1024, str(literal_of(ins_[wide][2])))

    # Both arms of the vibrate call. If either disappears the patch is switching to something else.
    c_, ins_ = body(dl, 'Lpoj;->f(I)V')
    if check('haptics: the vibrate call exists', ins_ is not None):
        check('haptics: it still branches on the primitive gate',
              any('Lpoj;->k(' in (a_ or '') for _pc, _n, a_ in ins_))
        check('haptics: the strength is scaled for the primitive arm',
              any(n_.startswith('const') and literal_of(a_) == 0x3c23d70a for _pc, n_, a_ in ins_))

    # ---- toolbar capacity
    #
    # Bigger Toolbar rewrites two literals and inserts nothing: the flag's compiled-in default in
    # <clinit>, and Gboard's own upper bound on it in the constructor. Both edits keep the
    # instruction format, so no branch offset moves -- which is exactly why the pins have to cover
    # the surrounding shape instead. A literal is not self-identifying, and rewriting the wrong 8
    # would compile, verify and run.
    bar = 'Lcom/google/android/libraries/inputmethod/accesspoint/widget/AccessPointsBar;'
    factory = f"{B['flag_store']}->d(Ljava/lang/String;JLjava/lang/String;)Lodi;"
    accessor = f"{B['flag_box']}->g()Ljava/lang/Object;"

    c, ins = body(dl, f'{bar}-><clinit>()V')
    if check('toolbar: the bar clinit exists', ins is not None):
        keys = [i for i, (_pc, n, a) in enumerate(ins)
                if n.startswith('const-string') and E['toolbar_capacity_flag'] in (a or '')]
        if check(f"toolbar: one {E['toolbar_capacity_flag']} in it", len(keys) == 1, str(len(keys))):
            k = keys[0]
            wide = [i for i in range(k + 1, len(ins)) if ins[i][1].startswith('const-wide')]
            if check('toolbar: a wide default follows the flag name', bool(wide)):
                di = wide[0]
                lit = re.search(r'#(-?0x[0-9a-fA-F]+|-?\d+)', ins[di][2] or '')
                check('toolbar: the flag default is unset',
                      lit is not None and int(lit.group(1), 0) == E['toolbar_stock_flag_default'],
                      (ins[di][2] or '').strip())
                gap = next((i - di - 1 for i in range(di + 1, len(ins))
                            if factory in (ins[i][2] or '')), None)
                check('toolbar: the default feeds the flag factory',
                      gap is not None and 0 <= gap <= 3, str(gap))

    ctor = f'{bar}-><init>(Landroid/content/Context;Landroid/util/AttributeSet;)V'
    c, ins = body(dl, ctor)
    if check('toolbar: the bar constructor exists', ins is not None):
        reads = [i for i, (_pc, _n, a) in enumerate(ins) if accessor in (a or '')]
        if check('toolbar: one capacity flag read in it', len(reads) == 1, str(len(reads))):
            fr = reads[0]
            writes = [i for i in range(fr, len(ins)) if ins[i][1] == 'iput']
            if check('toolbar: the clamped value is stored to an int field', bool(writes)):
                cw = writes[0]
                ceil = [i for i in range(fr, cw)
                        if (ins[i][2] or '').strip().endswith(f"#{E['toolbar_stock_ceiling']}")]
                if check('toolbar: one stock ceiling between the read and the store',
                         len(ceil) == 1, str(len(ceil))):
                    ci = ceil[0]
                    check('toolbar: the ceiling is what the flag is tested against',
                          ins[ci + 1][1] == 'if-gt', ins[ci + 1][1])
                    cr = regs(ins[ci][2])
                    cmp_regs = regs(ins[ci + 1][2])
                    check('toolbar: the test compares the register the ceiling was loaded into',
                          len(cr) == 1 and len(cmp_regs) == 2 and cmp_regs[1] == cr[0],
                          f'{cr} vs {cmp_regs}')
                    # The patch deliberately leaves the lower bound alone -- its register is reused
                    # further down as the getDimension index -- so its survival is a precondition.
                    # 18.0.3 rejects below the bound with if-lt; 18.6.3 writes it inverted as if-ge.
                    check('toolbar: the lower bound is still tested',
                          ins[ci + 2][1] in ('if-lt', 'if-ge'), ins[ci + 2][1])

    # ---- vibration
    #
    # Two constant-return patches. Each replaces the first two instructions with const/return,
    # so the pins check the methods exist with the expected shape — class, name, signature,
    # register count — and that the first two instructions are still the original ones the
    # patch overwrites. A bump that moves either name fails loudly here, which is the only
    # diagnostic a constant-return patch has.
    mode_desc = f"{E['vibration_mode_class']}->{E['vibration_mode_method']}(Landroid/content/Context;)I"
    c, ins = body(dl, mode_desc)
    if check('vibration: mode method exists', ins is not None, mode_desc):
        check('vibration: mode method register count',
              c['registers'] == E['vibration_mode_registers'],
              f'got {c["registers"]}')
        # The patch writes const/4 + return at indices 0 and 1; assert the originals are still
        # what the trace expected, so a restructured method body is caught before the patch
        # silently overwrites the wrong instructions.
        check('vibration: mode method opens with sget-object',
              ins[0][1] == 'sget-object', ins[0][1])

    # ---- phenotype flag locking
    flag_impl = B['flag_impl']
    flag_layer = B['flag_layer']
    impl_af = class_access_flags(dl, flag_impl)
    check('flag lock: flag impl class is present and public',
          impl_af is not None and bool(impl_af & 0x1), f'af={impl_af}')
    flag_name_field = f'{flag_impl}->a:Ljava/lang/String;'
    flag_default_field = f'{flag_layer}->a:{flag_layer}'
    check('flag lock: flag name field exists on flag impl',
          field_access_flags(dl, flag_name_field) is not None, flag_name_field)
    default_field_af = field_access_flags(dl, flag_default_field)
    check('flag lock: DEFAULT layer static field exists on flag layer enum',
          default_field_af is not None and bool(default_field_af & 0x8),
          f'af={default_field_af}')

    clinit_desc = f'{flag_impl}-><clinit>()V'
    c, ins = body(dl, clinit_desc)
    if check('flag lock: flag impl clinit exists', ins is not None, clinit_desc):
        check('flag lock: clinit register count',
              c['registers'] == E['flag_impl_clinit_registers'],
              f'got {c["registers"]}')
        check('flag lock: clinit ins count', c['ins'] == 0, f'got {c["ins"]}')
        maf = method_access_flags(dl, clinit_desc)
        check('flag lock: clinit is static', maf is not None and bool(maf & 0x8), f'af={maf}')
        values_desc = f'{flag_layer}->values()[{flag_layer}'
        check('flag lock: clinit opens with values() call',
              bool(ins) and ins[0][1] == 'invoke-static' and values_desc in (ins[0][2] or ''),
              str(ins[0] if ins else None))
        check('flag lock: clinit ends with return-void',
              bool(ins) and ins[-1][1] == 'return-void',
              str(ins[-1] if ins else None))

    set_desc = f'{flag_impl}->q({flag_layer}Ljava/lang/Object;)Z'
    c, ins = body(dl, set_desc)
    if check('flag lock: flag setter exists', ins is not None, set_desc):
        check('flag lock: setter register count',
              c['registers'] == E['flag_impl_set_registers'],
              f'got {c["registers"]}')
        check('flag lock: setter ins count',
              c['ins'] == E['flag_impl_set_ins'],
              f'got {c["ins"]}')
        maf = method_access_flags(dl, set_desc)
        check('flag lock: setter is non-static',
              maf is not None and not (maf & 0x8), f'af={maf}')
        check('flag lock: setter opens with sget-object on DEFAULT layer',
              len(ins) >= 2 and ins[0][1] == 'sget-object' and flag_default_field in (ins[0][2] or ''),
              str(ins[0] if ins else None))
        check('flag lock: setter immediately branches with if-ne',
              len(ins) >= 2 and ins[1][1] == 'if-ne',
              str(ins[1] if len(ins) >= 2 else None))

    flag_lazy_xml_field = f'{flag_impl}->k:Z'
    lazy_xml_af = field_access_flags(dl, flag_lazy_xml_field)
    check('flag lock: lazy-xml field exists on flag impl and is non-static',
          lazy_xml_af is not None and not (lazy_xml_af & 0x8), f'af={lazy_xml_af}')

    set_default_desc = f'{flag_impl}->n(Ljava/lang/Object;Z)Z'
    c, ins = body(dl, set_default_desc)
    if check('flag lock: default setter exists', ins is not None, set_default_desc):
        check('flag lock: default setter register count',
              c['registers'] == E['flag_impl_set_default_registers'],
              f'got {c["registers"]}')
        check('flag lock: default setter ins count',
              c['ins'] == E['flag_impl_set_default_ins'],
              f'got {c["ins"]}')
        check('flag lock: default setter try count',
              c['tries_size'] == E['flag_impl_set_default_tries'],
              f'tries={c["tries_size"]}')
        maf = method_access_flags(dl, set_default_desc)
        check('flag lock: default setter is non-static',
              maf is not None and not (maf & 0x8), f'af={maf}')
        check('flag lock: default setter opens with Flag [ / Resetting default constants',
              len(ins) > 10 and
              ins[0][1] == 'const-string' and
              string_of(ins[0][2]) == 'Flag [' and
              regs(ins[0][2])[:1] == [0] and
              string_of(ins[1][2]) == 'Resetting default value is disallowed [')
        de_calls = [i for i, (_pc, n_, a_) in enumerate(ins)
                    if n_.startswith('invoke') and
                    'Lj$/util/Objects;->deepEquals(Ljava/lang/Object;Ljava/lang/Object;)Z' in (a_ or '')]
        if check('flag lock: one Objects.deepEquals call in default setter',
                 len(de_calls) == 1 and de_calls[0] > 1, str(de_calls)):
            de_i = de_calls[0]
            check('flag lock: if-eqz guards Objects.deepEquals',
                  ins[de_i - 1][1] == 'if-eqz', ins[de_i - 1][1])
            aput_m = re.search(r'-> (\d+)$', ins[de_i - 1][2] or '')
            aput_pc = int(aput_m.group(1)) if aput_m else None
            aput_i = next((i for i, (pc_, _n, _a) in enumerate(ins) if pc_ == aput_pc), None)
            if check('flag lock: initial default branch targets aput-object',
                     aput_i is not None and ins[aput_i][1] == 'aput-object'):
                me_i = next((i for i in range(de_i + 1, aput_i)
                             if ins[i][1] == 'monitor-exit'), None)
                if check('flag lock: monitor-exit sits between deepEquals and aput-object',
                         me_i is not None and de_i + 4 < me_i):
                    me_pc = ins[me_i][0]
                    check('flag lock: isLazyXml branch targets monitor-exit',
                          ins[de_i + 4][1] == 'if-nez' and
                          re.search(rf'-> {me_pc}$', ins[de_i + 4][2] or '') is not None)
                    ret_m = re.search(r'-> (\d+)$', ins[me_i + 1][2] or '')
                    ret_pc = int(ret_m.group(1)) if ret_m else None
                    ret_i = next((i for i, (pc_, _n, _a) in enumerate(ins) if pc_ == ret_pc), None)
                    check('flag lock: monitor-exit jumps to return',
                          ins[me_i + 1][1].startswith('goto') and
                          ret_i is not None and ins[ret_i][1] == 'return')

    for flag in E['locked_stock_true_flags']:
        owner = find_string_holder(dl, flag)
        _c, hins = body(dl, f'{owner}-><clinit>()V') if owner else (None, None)
        layout = flag_layout(hins, flag) if hins else None
        if check(f'flag lock: stock-true flag {flag} is locatable', layout is not None, str(owner)):
            check(f'flag lock: {flag} still ships enabled in DEFAULT',
                  layout['effective'] == 1, f"effective={layout['effective']}")

    failed = check.finish()
    print('resolved handler Context field: ', handler_ctx)
    return failed


def main():
    if len(sys.argv) not in (2, 3):
        print(__doc__.strip().split('## Use')[1].split('## Updating')[0].strip(), file=sys.stderr)
        return 2
    tree = sys.argv[1]
    # Optional, because most checks only need the dex. The resource ids a patch emits cannot be
    # checked without it, and those checks report SKIP rather than passing when it is absent.
    apk = sys.argv[2] if len(sys.argv) == 3 else None
    dl = dexlib.load(tree)
    if not dl:
        print(f'no .dex files in {tree}', file=sys.stderr)
        return 2
    print(f'{len(dl)} dex files from {tree}\n')
    return 1 if run(dl, apk) else 0


if __name__ == '__main__':
    sys.exit(main())
