package authzlab;

import java.util.Map;

import org.apache.axis2.context.MessageContext;
import org.apache.synapse.AbstractSynapseHandler;
import org.apache.synapse.core.axis2.Axis2MessageContext;

/**
 * Lab only. The JWT handler answers a refused call with a status and an empty body, and keeps the reason in the
 * ERROR_CODE property. This copies it into a response header so the lab can assert the exact code.
 */
public class LabErrorCode extends AbstractSynapseHandler {

    @Override
    public boolean handleRequestInFlow(org.apache.synapse.MessageContext context) {
        return true;
    }

    @Override
    public boolean handleRequestOutFlow(org.apache.synapse.MessageContext context) {
        return true;
    }

    @Override
    public boolean handleResponseInFlow(org.apache.synapse.MessageContext context) {
        return true;
    }

    @Override
    @SuppressWarnings("unchecked")
    public boolean handleResponseOutFlow(org.apache.synapse.MessageContext context) {
        Object code = context.getProperty("ERROR_CODE");
        Object headers = ((Axis2MessageContext) context).getAxis2MessageContext()
                .getProperty(MessageContext.TRANSPORT_HEADERS);
        if (code != null && headers instanceof Map) {
            ((Map<String, Object>) headers).put("X-Lab-Error-Code", String.valueOf(code));
        }
        return true;
    }
}
