"""Local TLS fixture only; never contacts an ACME issuer or public IP."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "HTTPS smoke fixture")])
now = datetime.now(timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("15.164.142.164"))]), critical=False)
        .sign(key, hashes.SHA256()))
out = Path("/etc/letsencrypt/live/public-ip")
out.mkdir(parents=True, exist_ok=True)
(out / "fullchain.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
(out / "privkey.pem").write_bytes(key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
(out / "privkey.pem").chmod(0o600)
challenge = Path("/var/www/certbot/.well-known/acme-challenge")
challenge.mkdir(parents=True, exist_ok=True)
(challenge / "smoke").write_text("acme-smoke")
