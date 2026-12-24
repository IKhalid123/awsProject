import pytest

from helpers import FakeS3, seed_batch_inputs, seed_stream_inputs


@pytest.fixture
def s3():
    """A bucket holding the bronze inputs of both pipelines."""
    fake = FakeS3()
    seed_batch_inputs(fake)
    seed_stream_inputs(fake)
    return fake
