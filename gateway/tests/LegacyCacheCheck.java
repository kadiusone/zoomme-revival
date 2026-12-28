package io.kadius.zoomme.launcher;

import java.awt.image.BufferedImage;
import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import javax.imageio.ImageIO;

/** Host-side smoke test of the actual unchanged launcher gateway/cache classes. */
public final class LegacyCacheCheck {
    private static void require(boolean actual, String message) {
        if (!actual) throw new AssertionError(message);
    }

    public static void main(String[] args) throws Exception {
        GatewayClient client = new GatewayClient(args[0], args[1], new File(args[2]));
        ArrayList<String> expected = new ArrayList<String>(Arrays.asList(args).subList(4, args.length));
        String operation = args[3];
        if ("outage".equals(operation)) {
            try {
                client.refresh();
                throw new AssertionError("Expected a non-200 response");
            } catch (IOException expectedFailure) {
                require("HTTP 502".equals(expectedFailure.getMessage()), "expected 502, not a malformed catalog");
            }
        } else if (!"offline".equals(operation)) {
            require(client.refresh().equals(expected), "server order or UUID changed");
            for (String id : expected) {
                BufferedImage jpeg = ImageIO.read(client.photo(id));
                require(jpeg != null && jpeg.getWidth() == 160 && jpeg.getHeight() == 90, "invalid preview dimensions");
            }
        }
        ArrayList<String> stored = client.offline();
        require(stored.equals(expected), "the refresh changed the wrong cached UUIDs");
        SlideQueue slides = new SlideQueue(7L);
        slides.replaceItems(stored, false);
        require(slides.passOrder().equals(expected), "sequential cache order differs");
        slides.setMode(SlideQueue.MODE_SHUFFLE);
        require(slides.passOrder().size() == expected.size() &&
                new HashSet<String>(slides.passOrder()).equals(new HashSet<String>(expected)), "shuffle lost a source");
        System.out.println("PASS: GatewayClient and SlideQueue (host JVM), " + operation + ", " + expected.size() + " UUIDs");
    }
}
