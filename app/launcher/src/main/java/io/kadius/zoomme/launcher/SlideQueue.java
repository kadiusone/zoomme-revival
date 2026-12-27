package io.kadius.zoomme.launcher;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Random;

/**
 * Pure-Java slideshow queue. No Android dependencies; runnable and testable on a stock JDK.
 *
 * <p>Model: a master list of stable photo IDs plus one "pass" (display order) derived from it.
 * {@link #next()} advances one step forward through the pass (used by auto-advance and "next");
 * at the end of a pass a new pass is started (sequential repeats the same order, shuffle
 * reshuffles). {@link #previous()} rewinds one step within the pass (manual rewind may show a
 * previously seen photo). {@link #replaceItems} swaps the underlying list while keeping the
 * displayed photo until the next step.
 *
 * <p>Pass boundaries are tracked with a separate history stack: crossing forward pushes the
 * finished pass, and {@code previous()} at the start of a new pass returns to the actual last
 * photo of the previous pass instead of repositioning inside the new pass.
 */
public final class SlideQueue {
    public static final String MODE_SEQUENTIAL = "sequential";
    public static final String MODE_SHUFFLE = "shuffle";

    private final ArrayList<String> master = new ArrayList<String>();
    private final ArrayList<String> pass = new ArrayList<String>();
    private int pos = -1;
    private String mode = MODE_SEQUENTIAL;
    private final Random rng;
    /** Finished passes, newest last. Each entry is an independent snapshot. */
    private final ArrayList<ArrayList<String>> passHistory = new ArrayList<ArrayList<String>>();
    /** Positions within the corresponding entries of {@link #passHistory}. */
    private final ArrayList<Integer> passHistoryPos = new ArrayList<Integer>();
    /**
     * Pass to return to on the next {@link #next()} after {@link #previous()} crossed back across
     * a boundary, plus the position to show there.
     */
    private ArrayList<String> forwardPass;
    private int forwardPassPos;

    public SlideQueue(long seed) {
        this.rng = new Random(seed);
    }

    public String mode() {
        return mode;
    }

    public void setMode(String mode) {
        String m = MODE_SHUFFLE.equals(mode) ? MODE_SHUFFLE : MODE_SEQUENTIAL;
        if (m.equals(this.mode)) {
            return;
        }
        this.mode = m;
        rebuildPass(true);
    }

    public boolean isEmpty() {
        return master.isEmpty();
    }

    public int size() {
        return master.size();
    }

    public boolean contains(String id) {
        return indexOf(master, id) >= 0;
    }

    public String currentId() {
        if (pos < 0 || pos >= pass.size()) {
            return null;
        }
        return pass.get(pos);
    }

    public int passPosition() {
        return pos;
    }

    public int passSize() {
        return pass.size();
    }

    public List<String> passOrder() {
        return new ArrayList<String>(pass);
    }

    /**
     * Replace the underlying list. The displayed photo (if still present) is kept until the next
     * step; deleted IDs are dropped; new IDs are appended to the end of the current pass.
     *
     * @param ids        new master list (base order)
     * @param keepCurrent keep showing the current id instead of resetting to the first
     * @return the id that should be shown now (may be null)
     */
    public String replaceItems(List<String> ids, boolean keepCurrent) {
        String current = currentId();
        boolean passWasEmpty = pass.isEmpty();

        ArrayList<String> oldPassSnapshot = null;
        int oldCurrentPassPos = -1;
        if (keepCurrent) {
            oldPassSnapshot = new ArrayList<String>(pass);
            oldCurrentPassPos = pos;
        }

        ArrayList<String> nextMaster = new ArrayList<String>();
        for (int i = 0; i < master.size(); i++) {
            String id = master.get(i);
            if (indexOf(ids, id) >= 0) {
                nextMaster.add(id);
            }
        }
        for (int i = 0; i < ids.size(); i++) {
            String id = ids.get(i);
            if (indexOf(nextMaster, id) < 0) {
                nextMaster.add(id);
            }
        }
        master.clear();
        master.addAll(nextMaster);

        boolean currentPresent = current != null && indexOf(master, current) >= 0;

        ArrayList<String> survivors = new ArrayList<String>();
        for (int i = 0; i < pass.size(); i++) {
            String id = pass.get(i);
            if (indexOf(master, id) >= 0) {
                survivors.add(id);
            }
        }
        pass.clear();
        pass.addAll(survivors);
        for (int i = 0; i < master.size(); i++) {
            String id = master.get(i);
            if (indexOf(pass, id) < 0) {
                pass.add(id);
            }
        }

        if (MODE_SHUFFLE.equals(mode) && passWasEmpty) {
            Collections.shuffle(pass, rng);
        }

        if (keepCurrent && currentPresent) {
            pos = indexOf(pass, current);
            if (pos < 0) {
                pos = 0;
            }
        } else if (keepCurrent && !currentPresent && oldPassSnapshot != null
                && !pass.isEmpty() && oldCurrentPassPos >= 0) {
            // Current photo was removed: advance to the next surviving photo of this pass,
            // wrapping around, instead of rewinding to an already shown photo. If the immediate
            // successor was also deleted, keep searching until a surviving photo is found.
            int m = oldPassSnapshot.size();
            int successorPos = -1;
            for (int step = 1; step <= m; step++) {
                String cand = oldPassSnapshot.get((oldCurrentPassPos + step) % m);
                if (indexOf(pass, cand) >= 0) {
                    successorPos = indexOf(pass, cand);
                    break;
                }
            }
            pos = successorPos >= 0 ? successorPos : 0;
        } else {
            pos = pass.isEmpty() ? -1 : 0;
        }
        if (pass.isEmpty()) {
            pos = -1;
        }
        return currentId();
    }

    /**
     * Advance one step forward (auto-advance / "next"). Returns the id to show next, or null when
     * empty. At the end of a shuffle pass a new pass is started that never begins with the photo
     * that ended the previous pass (when there are at least 2 photos).
     */
    public String next() {
        // Return forward to the pass we left when going back across a boundary.
        if (forwardPass != null) {
            pass.clear();
            pass.addAll(forwardPass);
            pos = forwardPassPos;
            forwardPass = null;
            forwardPassPos = 0;
            return pass.get(pos);
        }
        if (pass.isEmpty()) {
            pos = -1;
            return null;
        }
        int n = pass.size();
        if (pos < 0) {
            pos = 0;
            return pass.get(0);
        }
        int nextPos = pos + 1;
        if (nextPos >= n) {
            // Cross forward: remember the finished pass as separate history.
            passHistory.add(new ArrayList<String>(pass));
            passHistoryPos.add(pos);
            String lastId = pass.get(n - 1);
            if (MODE_SHUFFLE.equals(mode) && n >= 2) {
                shufflePassExcluding(lastId);
            } else {
                rebuildPass(false);
            }
            if (pass.isEmpty()) {
                pos = -1;
                return null;
            }
            pos = 0;
            return pass.get(0);
        }
        pos = nextPos;
        return pass.get(pos);
    }

    /**
     * Move one step back (manual rewind). Returns the id to show, or null when empty.
     */
    public String previous() {
        if (pass.isEmpty()) {
            pos = -1;
            return null;
        }
        if (pos > 0) {
            pos--;
            return pass.get(pos);
        }
        if (pos < 0) {
            pos = pass.size() - 1;
            return pass.get(pos);
        }
        // pos == 0: cross back to the previous pass via the separate history state rather than
        // repositioning inside the new pass.
        if (!passHistory.isEmpty()) {
            forwardPass = new ArrayList<String>(pass);
            forwardPassPos = 0;
            int lastIdx = passHistory.size() - 1;
            pass.clear();
            pass.addAll(passHistory.remove(lastIdx));
            pos = passHistoryPos.remove(lastIdx);
            return pass.get(pos);
        }
        // No history: wrap to the end of the current pass (manual rewind).
        pos = pass.size() - 1;
        return pass.get(pos);
    }

    private void rebuildPass(boolean keepCurrent) {
        String current = currentId();
        pass.clear();
        for (int i = 0; i < master.size(); i++) {
            pass.add(master.get(i));
        }
        if (MODE_SHUFFLE.equals(mode)) {
            Collections.shuffle(pass, rng);
        }
        if (keepCurrent && current != null && indexOf(pass, current) >= 0) {
            pos = indexOf(pass, current);
        } else {
            pos = pass.isEmpty() ? -1 : 0;
        }
    }

    /**
     * Reshuffle the pass so that its first photo differs from {@code lastId} (the photo that ended
     * the previous pass), whenever there are at least 2 photos.
     */
    private void shufflePassExcluding(String lastId) {
        pass.clear();
        for (int i = 0; i < master.size(); i++) {
            pass.add(master.get(i));
        }
        Collections.shuffle(pass, rng);
        for (int attempt = 0; attempt < 10 && pass.size() >= 2 && pass.get(0).equals(lastId); attempt++) {
            Collections.shuffle(pass, rng);
        }
        if (pass.size() >= 2 && pass.get(0).equals(lastId)) {
            Collections.swap(pass, 0, 1);
        }
        pos = 0;
    }

    private static int indexOf(List<String> list, String id) {
        for (int i = 0; i < list.size(); i++) {
            if (list.get(i).equals(id)) {
                return i;
            }
        }
        return -1;
    }
}
