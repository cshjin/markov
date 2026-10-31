def test_chunked_body_cannot_bypass_request_size_limit(client, config):
    size = config.max_checkpoint_bytes * 3
    response = client.post(
        "/v1/auth/login",
        content=iter([b"x" * (size // 2 + 1), b"x" * (size // 2 + 1)]),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "BODY_TOO_LARGE"
    assert response.headers["X-Request-ID"]
