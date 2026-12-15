package io.meridian.mxtl.reversal;

import static org.junit.jupiter.api.Assertions.assertEquals;

import io.meridian.mxtl.config.MxtlProperties;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;

/** D-CH40-3 refusals that need no database: they are decided before the ledger is touched (null ledger here). */
class ReversalServiceTest {

    private static ReversalService with(String mechanism) {
        MxtlProperties.Recon recon = new MxtlProperties.Recon(Duration.ofMinutes(1), 2, null, "NGB", List.of("1.0"), mechanism);
        MxtlProperties props = new MxtlProperties(null, null, null, null, null, null, null, null, recon);
        return new ReversalService(null, null, props);
    }

    @Test
    void unknownMechanismRefusesEveryRequest() {                                         // T40-16
        ReversalService.Result r = with("unknown").request("01ARYZ6S41TSV4RRFFQ69G5FAV", "ops.a", "ops.b", "dup");
        assertEquals(409, r.status());
        assertEquals("reversal-mechanism-unknown", r.problem());
        assertEquals(409, with(null).request("01ARYZ6S41TSV4RRFFQ69G5FAV", "ops.a", "ops.b", "dup").status());
    }

    @Test
    void oneNameIsNeverFourEyes() {
        assertEquals(422, with("file").request("01ARYZ6S41TSV4RRFFQ69G5FAV", "ops.a", "ops.a", "dup").status());
        assertEquals(422, with("file").request("01ARYZ6S41TSV4RRFFQ69G5FAV", "ops.a", " ", "dup").status());
        assertEquals(422, with("file").refuse("01ARYZ6S41TSV4RRFFQ69G5FAV", "ops.a", "ops.a", "letter").status());
    }
}
