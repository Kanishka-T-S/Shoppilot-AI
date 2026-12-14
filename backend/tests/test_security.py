from app.security import hash_password, verify_password


def test_scrypt_password_hash_verifies_without_storing_plaintext():
    password = "Strong-Example-Password-123"
    password_hash = hash_password(password)

    assert password not in password_hash
    assert verify_password(password, password_hash)
    assert not verify_password("incorrect-password", password_hash)
    assert not verify_password(password, None)
