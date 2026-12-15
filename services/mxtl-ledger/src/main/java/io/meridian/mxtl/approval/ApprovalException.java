package io.meridian.mxtl.approval;

/** A refused approval: 401 approval-required/approval-invalid, 403 approval-role, 422 four-eyes, 503 approvals-unavailable. */
public final class ApprovalException extends RuntimeException {

    private final int status;
    private final String problem;

    public ApprovalException(int status, String problem, String detail) {
        super(detail, null, false, false);
        this.status = status;
        this.problem = problem;
    }

    public int status() { return status; }

    public String problem() { return problem; }
}
