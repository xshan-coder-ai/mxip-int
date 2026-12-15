package io.meridian.mxtl.approval;

import io.meridian.mxtl.web.Problems;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/** Maps a refused approval to an RFC 9457 problem; the detail never echoes the token. */
@RestControllerAdvice
public class ApprovalAdvice {

    @ExceptionHandler(ApprovalException.class)
    public ResponseEntity<byte[]> refused(ApprovalException e) {
        return Problems.of(e.status(), e.problem(), e.getMessage(), null);
    }
}
