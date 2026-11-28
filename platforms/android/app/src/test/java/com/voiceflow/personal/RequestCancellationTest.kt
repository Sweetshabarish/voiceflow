package com.voiceflow.personal

import org.junit.Assert.*
import org.junit.Test
import java.net.URL
import java.security.Principal
import java.security.cert.Certificate
import java.util.concurrent.CancellationException
import javax.net.ssl.HttpsURLConnection

class RequestCancellationTest {
    private class Connection : HttpsURLConnection(URL("https://api.openai.com/v1/responses")) {
        var disconnected = false
        override fun disconnect() { disconnected = true }
        override fun connect() = Unit
        override fun usingProxy() = false
        override fun getCipherSuite() = "test"
        override fun getLocalCertificates(): Array<Certificate>? = null
        override fun getServerCertificates(): Array<Certificate> = emptyArray()
        override fun getPeerPrincipal(): Principal? = null
        override fun getLocalPrincipal(): Principal? = null
    }

    @Test fun `cancel disconnects active request and prevents next phase`() {
        val token = RequestCancellation()
        val connection = Connection()
        token.attach(connection)
        token.cancel()
        assertTrue(connection.disconnected)
        assertTrue(token.isCancelled)
        try { token.check(); fail("Cancellation must stop cleanup") } catch (_: CancellationException) { }
    }

    @Test fun `cancel before attach rejects network request`() {
        val token = RequestCancellation()
        token.cancel()
        try { token.attach(Connection()); fail("Cancelled operation cannot attach a request") } catch (_: CancellationException) { }
    }

    @Test fun `detached old request cannot clear newer request`() {
        val token = RequestCancellation()
        val old = Connection()
        val next = Connection()
        token.attach(old)
        token.detach(old)
        token.attach(next)
        token.detach(old)
        token.cancel()
        assertFalse(old.disconnected)
        assertTrue(next.disconnected)
    }
}
