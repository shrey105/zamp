from fastapi.testclient import TestClient

TEST_PASSWORD = "local-reviewer-test-password"


class ReviewerClient(TestClient):
    """Existing API tests exercise the authenticated reviewer workspace."""
    def __enter__(self):
        client = super().__enter__()
        response = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
        assert response.status_code == 200, response.text
        return client
