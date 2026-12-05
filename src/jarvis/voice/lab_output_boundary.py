"""Optional cancellation identity shared by the lab's physical output chain.

No SDK or audio-device imports: baseline wrappers retain their dependencies.
"""


def lab_cancellation_token(output):
    for _ in range(8):
        token = getattr(output, "_jarvis_lab_cancellation_token", None)
        if callable(token):
            return token()
        output = getattr(output, "next_in_chain", None)
        if output is None:
            break
    return None
