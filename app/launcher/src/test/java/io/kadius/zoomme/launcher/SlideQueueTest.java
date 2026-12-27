package io.kadius.zoomme.launcher;

import java.util.ArrayList;
import java.util.List;

/**
 * Deterministic tests for {@link SlideQueue}.
 *
 * <p>Pure Java: compile and run with a stock JDK, no Gradle and no dependency downloads:
 * <pre>
 *   javac app/launcher/src/main/java/io/kadius/zoomme/launcher/SlideQueue.java \
 *         app/launcher/src/test/java/io/kadius/zoomme/launcher/SlideQueueTest.java
 *   java -cp app/launcher/src/main/java:app/launcher/src/test/java io.kadius.zoomme.launcher.SlideQueueTest
 * </pre>
 *
 * <p>{@link #next()} advances one step forward and returns the photo to show next (the currently
 * displayed photo is read via {@link #currentId()}).
 */
public final class SlideQueueTest {
    private static int failures = 0;

    public static void main(String[] args) {
        testEmptyQueue();
        testSingleItem();
        testSequentialFullPass();
        testShufflePassIsPermutation();
        testShufflePassChangeNoBoundaryRepeat();
        testManualHistoryRewind();
        testReplaceItemsKeepsCurrent();
        testReplaceItemsSkipsDeletedAppendsNew();
        testReplaceItemsEmptySuccess();
        testSequentialStableAcrossPasses();
        testSetModeBeforeReplaceItemsShufflesFirstPass();
        testPreviousAfterBoundaryReturnsOldPassLast();
        testNextAfterPreviousReturnsFirstOfNewPass();
        testReplaceItemsCurrentDeletedGoesToSurvivingSuccessor();
        testSequentialRefreshUsesNewOrder();
        testUnchangedRefreshKeepsBoundaryHistory();
        if (failures > 0) {
            System.out.println("FAILED: " + failures + " test(s)");
            System.exit(1);
        }
        System.out.println("ALL SLIDE QUEUE TESTS PASSED");
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            failures++;
            System.out.println("FAIL: " + message);
        } else {
            System.out.println("ok: " + message);
        }
    }

    private static List<String> list(String... ids) {
        List<String> out = new ArrayList<String>();
        for (String id : ids) {
            out.add(id);
        }
        return out;
    }

    private static void testEmptyQueue() {
        SlideQueue q = new SlideQueue(1L);
        check(q.isEmpty(), "empty queue is empty");
        check(q.size() == 0, "empty queue size 0");
        check(q.currentId() == null, "empty queue currentId null");
        check(q.next() == null, "empty queue next null");
        check(q.previous() == null, "empty queue previous null");
    }

    private static void testSingleItem() {
        SlideQueue q = new SlideQueue(1L);
        q.replaceItems(list("a"), false);
        check(!q.isEmpty() && q.size() == 1, "single item size 1");
        check("a".equals(q.currentId()), "single item currentId a");
        check("a".equals(q.next()), "single item next stays a");
        check("a".equals(q.next()), "single item next stays a again");
        check("a".equals(q.previous()), "single item previous stays a");
    }

    private static void testSequentialFullPass() {
        SlideQueue q = new SlideQueue(1L);
        q.replaceItems(list("a", "b", "c", "d"), false);
        check(q.mode().equals(SlideQueue.MODE_SEQUENTIAL), "default mode sequential");
        check(list("a", "b", "c", "d").equals(q.passOrder()),
            "sequential pass order a,b,c,d");
        check("a".equals(q.currentId()), "sequential starts at a");
        List<String> seen = new ArrayList<String>();
        seen.add(q.currentId());
        for (int i = 0; i < 4; i++) {
            seen.add(q.next());
        }
        // next() advances before returning: a(current), b, c, d, then wrap to a
        check(seen.equals(list("a", "b", "c", "d", "a")),
            "sequential full pass yields a,b,c,d then wraps to a");
        check(seen.size() == 5 && seen.get(0).equals("a") && seen.get(4).equals("a")
                && !seen.get(1).equals("a") && !seen.get(2).equals("a") && !seen.get(3).equals("a"),
            "sequential pass has no duplicates before wrap");
    }

    private static void testShufflePassIsPermutation() {
        SlideQueue q = new SlideQueue(42L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d"), false);
        check(q.mode().equals(SlideQueue.MODE_SHUFFLE), "shuffle mode set");
        List<String> order = q.passOrder();
        check(order.size() == 4, "shuffle pass size 4");
        check(new ArrayList<String>(order).containsAll(list("a", "b", "c", "d"))
                && list("a", "b", "c", "d").containsAll(order),
            "shuffle pass is a permutation (same set, no dups)");
        // walk one full pass without duplicates; stop when a new pass starts (pos returns to 0)
        List<String> seen = new ArrayList<String>();
        seen.add(q.currentId());
        for (int i = 0; i < 10; i++) {
            String id = q.next();
            if (id == null) {
                break;
            }
            if (q.passPosition() == 0) {
                break; // new pass started; id belongs to next pass
            }
            check(!seen.contains(id), "shuffle walk no duplicate (" + id + ")");
            seen.add(id);
        }
        check(seen.size() == 4, "shuffle walk covered all 4 exactly once");
    }

    private static void testShufflePassChangeNoBoundaryRepeat() {
        SlideQueue q = new SlideQueue(7L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d", "e"), false);
        // advance until a new pass starts (pos returns to 0); capture old last + new first
        String oldLast = q.currentId();
        String newFirst = null;
        for (int i = 0; i < q.passSize() + 2; i++) {
            String id = q.next();
            if (id == null) {
                break;
            }
            if (q.passPosition() == 0) {
                newFirst = id;
                break;
            }
            oldLast = id;
        }
        check(newFirst != null, "a new shuffle pass starts after the old one ends");
        check(newFirst != null && !newFirst.equals(oldLast),
            "pass boundary no repeat: oldLast=" + oldLast + " newFirst=" + newFirst);

        // repeat many cycles for confidence
        SlideQueue q2 = new SlideQueue(99L);
        q2.setMode(SlideQueue.MODE_SHUFFLE);
        q2.replaceItems(list("a", "b", "c", "d", "e"), false);
        int cycles = 0;
        for (int p = 0; p < 30; p++) {
            String pl = q2.currentId();
            String nf = null;
            for (int i = 0; i < q2.passSize() + 2; i++) {
                String id = q2.next();
                if (id == null) {
                    break;
                }
                if (q2.passPosition() == 0) {
                    nf = id;
                    break;
                }
                pl = id;
            }
            if (nf != null) {
                check(!nf.equals(pl), "cycle " + p + " boundary no repeat");
                cycles++;
            }
        }
        check(cycles == 30, "completed 30 boundary cycles");
    }

    private static void testManualHistoryRewind() {
        SlideQueue q = new SlideQueue(3L);
        q.replaceItems(list("a", "b", "c"), false);
        check("a".equals(q.currentId()), "starts at a");
        check("b".equals(q.next()), "next to b");
        check("c".equals(q.next()), "next to c");
        check("b".equals(q.previous()), "previous from c to b (manual history)");
        check("a".equals(q.previous()), "previous from b to a");
    }

    private static void testReplaceItemsKeepsCurrent() {
        SlideQueue q = new SlideQueue(5L);
        q.replaceItems(list("a", "b", "c"), false);
        check("a".equals(q.currentId()), "current a");
        check("b".equals(q.next()), "moved to b");
        // list change keeps b until the next step
        String kept = q.replaceItems(list("b", "c", "d"), true);
        check("b".equals(kept), "replaceItems keeps current b");
        check("b".equals(q.currentId()), "currentId still b");
        check("c".equals(q.next()), "next from b advances to c (a removed, d appended)");
        check("d".equals(q.next()), "then d");
    }

    private static void testReplaceItemsSkipsDeletedAppendsNew() {
        SlideQueue q = new SlideQueue(5L);
        q.replaceItems(list("a", "b", "c"), false); // sequential: pass [a,b,c], pos 0
        check("b".equals(q.next()), "moved to b");
        String current = q.currentId(); // b
        // delete a, keep b,c, append d,e at end of pass
        String kept = q.replaceItems(list("b", "c", "d", "e"), true);
        check(current.equals(kept) && kept.equals("b"), "kept displayed " + current);
        check("b".equals(q.currentId()), "currentId still b");
        check(!q.passOrder().contains("a"), "deleted a skipped");
        check(q.passOrder().contains("d") && q.passOrder().contains("e"), "new d,e present");
        int size = q.passSize();
        check(q.passOrder().indexOf("d") == size - 2, "d appended to end of pass");
        check(q.passOrder().indexOf("e") == size - 1, "e appended to end of pass");
        check(q.size() == 4, "master size 4 after add/remove");
    }

    private static void testReplaceItemsEmptySuccess() {
        SlideQueue q = new SlideQueue(1L);
        q.replaceItems(list("a", "b"), false);
        q.replaceItems(list(), true);
        check(q.isEmpty(), "empty refresh => empty queue");
        check(q.currentId() == null, "empty refresh currentId null");
    }

    private static void testSequentialStableAcrossPasses() {
        SlideQueue q = new SlideQueue(1L);
        q.replaceItems(list("x", "y"), false);
        check("x".equals(q.currentId()), "sequential starts x");
        List<String> seen = new ArrayList<String>();
        for (int i = 0; i < 6; i++) {
            seen.add(q.next());
        }
        check(seen.equals(list("y", "x", "y", "x", "y", "x")),
            "sequential stable y,x,y,x,y,x across passes");
    }

    private static void testSetModeBeforeReplaceItemsShufflesFirstPass() {
        SlideQueue q = new SlideQueue(42L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d"), false);
        check(q.mode().equals(SlideQueue.MODE_SHUFFLE), "shuffle mode set before replaceItems");
        // Fixed seed yields a deterministic first pass that differs from the input order.
        check(q.passOrder().equals(list("d", "b", "a", "c")),
            "first pass shuffled to d,b,a,c (seed 42), not a,b,c,d");
        check(!q.passOrder().equals(list("a", "b", "c", "d")), "first pass differs from input order");
        check("d".equals(q.currentId()), "first pass starts at d, not input-first a");
        // Walk the first pass: covers every photo exactly once, no prefix skipped.
        List<String> seen = new ArrayList<String>();
        seen.add(q.currentId());
        boolean wrapped = false;
        for (int i = 0; i < 6; i++) {
            String id = q.next();
            if (id == null) {
                break;
            }
            if (q.passPosition() == 0 && seen.size() > 1) {
                wrapped = true; // new pass started; id belongs to the next pass
                break;
            }
            check(!seen.contains(id), "shuffle first pass no duplicate (" + id + ")");
            seen.add(id);
        }
        check(wrapped, "shuffle first pass ends and a new pass starts");
        check(seen.equals(list("d", "b", "a", "c")),
            "shuffle first pass covers d,b,a,c exactly once");
        check(new ArrayList<String>(q.passOrder()).containsAll(list("a", "b", "c", "d"))
                && list("a", "b", "c", "d").containsAll(q.passOrder()),
            "first pass remains a permutation of the input");
    }

    private static void testPreviousAfterBoundaryReturnsOldPassLast() {
        SlideQueue q = new SlideQueue(1L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d"), false);
        // Walk to the end of the first pass; seed 1 ends it on c and starts the new pass on d
        // with c not last in the new pass ([d, a, c, b]).
        String oldLast = q.currentId();
        String newFirst = null;
        List<String> newPass = null;
        for (int i = 0; i < q.passSize() + 2; i++) {
            String id = q.next();
            if (id == null) {
                break;
            }
            if (q.passPosition() == 0) {
                newFirst = id;
                newPass = q.passOrder();
                break;
            }
            oldLast = id;
        }
        check(newFirst != null, "a new shuffle pass starts after the old one ends");
        check(!newFirst.equals(oldLast), "boundary first differs from old pass last");
        // Previous at the start of the new pass uses the separate history state and returns the
        // actual last photo of the old pass, without repositioning inside the new pass.
        check(oldLast.equals(q.previous()),
            "previous after boundary returns old pass last (" + oldLast + ")");
        // The cursor is now on the last photo of the old pass (separate history state), not
        // repositioned inside the new pass.
        check(oldLast.equals(q.currentId()), "currentId is old pass last (" + oldLast + ")");
        check(q.passPosition() == q.passSize() - 1, "cursor at last position of old pass");
    }

    private static void testNextAfterPreviousReturnsFirstOfNewPass() {
        SlideQueue q = new SlideQueue(1L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d"), false);
        String oldLast = q.currentId();
        String newFirst = null;
        for (int i = 0; i < q.passSize() + 2; i++) {
            String id = q.next();
            if (id == null) {
                break;
            }
            if (q.passPosition() == 0) {
                newFirst = id;
                break;
            }
            oldLast = id;
        }
        check(newFirst != null, "boundary reached");
        check(!newFirst.equals(oldLast), "boundary first differs from old pass last");
        check(oldLast.equals(q.previous()), "previous returns old pass last (" + oldLast + ")");
        // Next after previous returns to the first photo of the new pass, not a re-shuffle.
        check(newFirst.equals(q.next()),
            "next after previous returns first of new pass (" + newFirst + ")");
        check(q.passPosition() == 0, "cursor at first of new pass");
    }

    private static void testReplaceItemsCurrentDeletedGoesToSurvivingSuccessor() {
        SlideQueue q = new SlideQueue(42L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        q.replaceItems(list("a", "b", "c", "d", "e"), false);
        List<String> order = q.passOrder();
        q.next();
        String survivor = order.get(3);
        q.replaceItems(list(order.get(0), survivor, order.get(4), "new"), true);
        check(survivor.equals(q.currentId()), "refresh skips two removed photos to the next survivor");
        check(order.get(4).equals(q.next()), "remaining old photo comes before the new photo");
        check("new".equals(q.next()), "new photo ends this pass");
    }

    private static void testSequentialRefreshUsesNewOrder() {
        SlideQueue q = new SlideQueue(1L);
        q.replaceItems(list("a", "b", "c"), false);
        q.next();
        q.replaceItems(list("b", "c", "a"), true);
        check("b".equals(q.currentId()), "sequential refresh preserves the displayed ID");
        check("c".equals(q.next()), "sequential refresh follows the new album order");
        q.replaceItems(list("a", "b"), true);
        check("a".equals(q.currentId()), "sequential refresh starts at first ID if current disappears");
    }

    private static void testUnchangedRefreshKeepsBoundaryHistory() {
        SlideQueue q = new SlideQueue(42L);
        q.setMode(SlideQueue.MODE_SHUFFLE);
        List<String> ids = list("a", "b", "c", "d");
        q.replaceItems(ids, false);
        List<String> old = q.passOrder();
        for (int i = 1; i < ids.size(); i++) {
            q.next();
        }
        String first = q.next();
        q.replaceItems(ids, true);
        check(old.get(3).equals(q.previous()), "unchanged refresh retains the previous pass");
        check(old.get(2).equals(q.previous()), "previous keeps browsing the old pass");
        check(old.get(3).equals(q.next()), "next finishes the old pass at the proper position");
        check(first.equals(q.next()), "next returns to the new pass without reshuffling");
    }
}
