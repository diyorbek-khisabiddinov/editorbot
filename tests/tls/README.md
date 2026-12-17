Test-only certificates for tests/test_tls.py: a made-up "network root" (ca.pem, and ca.cer as DER)
and a localhost server certificate signed by it (server.pem + server.key). The root's private key
was deleted after signing, so nothing else can be signed with it. No real computer trusts this
root; the tests check that a call fails without it and works when it is given in CA_BUNDLE.
