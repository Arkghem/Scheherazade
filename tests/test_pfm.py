from __future__ import annotations

import numpy as np
import pytest

from daqs import exr


def test_roundtrip_is_exact():
    rng = np.random.default_rng(0)
    image = (rng.random((13, 17, 3)) * 10).astype(np.float32)
    out = exr.read_pfm_bytes(exr.write_pfm_bytes(image))
    np.testing.assert_array_equal(out, image)


def test_row_order_is_top_down():
    image = np.zeros((4, 5, 3), dtype=np.float32)
    for y in range(4):
        image[y, :, :] = y + 1
    out = exr.read_pfm_bytes(exr.write_pfm_bytes(image))
    assert [float(out[y, 0, 0]) for y in range(4)] == [1, 2, 3, 4]


def test_truncated_file_is_rejected():
    data = exr.write_pfm_bytes(np.ones((4, 5, 3), dtype=np.float32))
    with pytest.raises(exr.PfmError):
        exr.read_pfm_bytes(data[:-7])


def test_big_endian_file_is_read():
    # PFM scale > 0 means big-endian floats; rows are stored bottom-to-top.
    image = np.array(
        [
            [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
            [[3.0, 3.0, 3.0], [4.0, 4.0, 4.0]],
        ],
        dtype=np.float32,
    )
    header = b"PF\n2 2\n1.000000\n"
    rows = np.ascontiguousarray(image[::-1], dtype=">f4").tobytes()
    out = exr.read_pfm_bytes(header + rows)
    np.testing.assert_array_equal(out, image)


def test_grayscale_roundtrip():
    image = np.arange(12, dtype=np.float32).reshape(3, 4, 1)
    out = exr.read_pfm_bytes(exr.write_pfm_bytes(image))
    np.testing.assert_array_equal(out, image)


def test_pfm_size():
    data = exr.write_pfm_bytes(np.ones((7, 9, 3), dtype=np.float32))
    assert exr.pfm_size(data) == (9, 7)


def test_tonemap_is_bounded():
    image = np.array([[[0.0, 0.5, 100.0]]], dtype=np.float32)
    out = exr.tonemap(image, exposure=1.0)
    assert out.shape == image.shape
    assert np.all(out >= 0.0) and np.all(out <= 1.0)


def test_save_png(tmp_path):
    image = np.full((8, 8, 3), 0.5, dtype=np.float32)
    path = tmp_path / "preview.png"
    exposure = exr.save_png(path, image)
    assert path.is_file() and path.stat().st_size > 0
    assert exposure > 0


def test_psnr_identity():
    image = np.ones((4, 4, 3), dtype=np.float32)
    assert exr.psnr(image, image) == float("inf")
    assert exr.rmse(image, image) == 0.0
