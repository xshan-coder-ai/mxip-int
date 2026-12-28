package io.meridian.mi.bank;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotSame;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class BankRoutesTest {

    @TempDir Path dir;
    private final BankRoutes.Bank ngb = new BankRoutes.Bank("NGB", null, new BankTokens(null, null, null, Clock.systemUTC()));

    private BankRoutes routes(String text) throws Exception {
        return BankRoutes.load(ngb, Files.writeString(dir.resolve("routes.properties"), text).toString(), Clock.systemUTC());
    }

    @Test
    void withoutRoutesEverythingGoesToTheFirstBank() {
        BankRoutes r = BankRoutes.load(ngb, null, Clock.systemUTC());
        assertEquals("NGB", r.forAccount("EBB0011223344").id());
        assertNull(r.forAccount("NGB0012345678").url());
    }

    @Test
    void theBeginningOfTheAccountNumberDecides() throws Exception {
        BankRoutes r = routes("EBB.url=http://east/x\nCV.url=http://cv/x\nCVB.url=http://cedar/x\n");
        assertEquals("http://east/x", r.forAccount("EBB0011223344").url());
        assertEquals("CVB", r.forAccount("CVB0077889900").id());          // the longest beginning wins
        assertEquals("CV", r.forAccount("CV10077889900").id());
        assertEquals("NGB", r.forAccount("XYZ0077889900").id());
        assertEquals("NGB", r.forAccount(null).id());
        assertEquals("EBB", r.byId("EBB").id());
        assertNotSame(r.byId("EBB").tokens(), r.byId("CVB").tokens());
    }

    @Test
    void aBrokenRouteStopsTheStart() {
        assertThrows(IllegalStateException.class, () -> routes("EBB.token_url=http://east/t\n"));
        assertThrows(IllegalStateException.class, () -> BankRoutes.load(ngb, "/nowhere/routes", Clock.systemUTC()));
    }
}
