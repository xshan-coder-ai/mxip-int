package io.meridian.mxtl.domain;

import java.security.SecureRandom;

/** Monotonic-enough ULID (Crockford base32, 26 chars) for mx_txn_id. */
public final class Ulid {
    private static final char[] ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ".toCharArray();
    private static final SecureRandom RANDOM = new SecureRandom();

    private Ulid() {}

    public static String next() {
        return of(System.currentTimeMillis(), RANDOM);
    }

    static String of(long epochMillis, SecureRandom random) {
        if (epochMillis < 0 || epochMillis > 0xFFFF_FFFF_FFFFL) {
            throw new IllegalArgumentException("timestamp out of ULID range");
        }
        char[] out = new char[26];
        long t = epochMillis;
        for (int i = 9; i >= 0; i--) {
            out[i] = ALPHABET[(int) (t & 31)];
            t >>>= 5;
        }
        byte[] rnd = new byte[10];
        random.nextBytes(rnd);
        // 80 random bits -> 16 chars of 5 bits
        long hi = 0, lo = 0;
        for (int i = 0; i < 5; i++) hi = (hi << 8) | (rnd[i] & 0xFF);
        for (int i = 5; i < 10; i++) lo = (lo << 8) | (rnd[i] & 0xFF);
        for (int i = 25; i >= 18; i--) { out[i] = ALPHABET[(int) (lo & 31)]; lo >>>= 5; }
        for (int i = 17; i >= 10; i--) { out[i] = ALPHABET[(int) (hi & 31)]; hi >>>= 5; }
        return new String(out);
    }

    public static boolean isValid(String s) {
        if (s == null || s.length() != 26 || s.charAt(0) > '7') return false;
        for (char c : s.toCharArray()) {
            if (new String(ALPHABET).indexOf(c) < 0) return false;
        }
        return true;
    }
}
