"""
商品条码 -> 二维码 SVG。

为什么在服务端生成而不是前端：
- 只多一个纯 Python 依赖（qrcode），前端包体积不变；
- SVG 是矢量的，放大到 A4 打印也不糊；
- 以后要做批量标签页，直接把一堆 <img src="/api/skus/1/qr.svg"> 排进表格就行。

内容就是包装商品条码本身（如 6901234567890），扫码页扫这个二维码等价于扫包装条码。
改成 URL 的话，手机系统相机扫码能直接开 App，但那要求外网可达 + 固定域名，
本地开发阶段先不引入这层耦合。
"""

from __future__ import annotations

import io

import qrcode
import qrcode.image.svg


def svg_bytes(text: str, box_size: int = 10) -> bytes:
    """
    生成二维码 SVG 字节流。

    border=2 是二维码规范要求的最小静区（4 个模块会更保险，
    但贴纸寸土寸金，2 在手机屏上识别率已经够）。
    """
    image = qrcode.make(
        text,
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=box_size,
        border=2,
    )
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue()
