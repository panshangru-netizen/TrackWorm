"""Use the macOS trust store for HTTPS in the frozen app."""

import truststore

truststore.inject_into_ssl()
