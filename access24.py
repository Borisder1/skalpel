"""Domain-separated viewer and upload credentials. No exchange keys."""
import hmac
import os


def key(role):
    secret=os.environ.get('SKALPEL24_SECRET','')
    if len(secret)<40:
        raise RuntimeError('missing panel configuration')
    token=hmac.digest(secret.encode(),role.encode(),'sha256').hex()
    return token[:24] if role=='viewer' else token
