# Called by API Manager's built-in opaPolicy (v1). API Manager posts
# {"input": {method, path, requestOrigin, apiContext, transportHeaders}} to <serverUrl>/authzlab/allow
# and lets the request through only when the result is true.
package authzlab

default allow := false

allow if input.method == "GET"

allow if {
	input.method == "POST"
	branch == "HQ"
}

# Header names arrive in whatever case the client used (X-Branch, x-branch), so compare them in lower case.
branch := value if {
	some name, value in input.transportHeaders
	lower(name) == "x-branch"
}
