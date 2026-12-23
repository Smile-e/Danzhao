from app import service


def create_previewed_batch(conn, payload):
    signature = service.preview_identity_batch(conn, payload)["preview_signature"]
    return service.create_identity_batch_job(conn, {**payload, "preview_signature": signature})
