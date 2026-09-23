from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
import cv2
import re
import numpy as np
import logging
from typing import Optional, Dict, Any

from lottemart import LotteMartScraper, transform_to_schema, sync_product_categories_and_units

# Cấu hình logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("WMS_SCANNER")

app = FastAPI(title="WMS Scanner & Lotte Mart Product Service")

# Cấu hình CORS cho phép React frontend gọi API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Khởi tạo scraper Lotte Mart (chi nhánh mặc định Nam Sài Gòn)
scraper = LotteMartScraper(store_code="nsg")

try:
    from pyzbar.pyzbar import decode
    has_pyzbar = True
except (ImportError, Exception):
    decode = None
    has_pyzbar = False
    logger.warning("Thư viện pyzbar/zbar không tìm thấy trên hệ thống. Sử dụng OpenCV Barcode/QR detector làm fallback.")

barcode_detector = cv2.barcode.BarcodeDetector() if hasattr(cv2, 'barcode') and hasattr(cv2.barcode, 'BarcodeDetector') else None
qr_detector = cv2.QRCodeDetector() if hasattr(cv2, 'QRCodeDetector') else None

def decode_barcode(image):
    # 1. Chuyển sang ảnh xám
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    
    # 2. Thử giải mã bằng pyzbar nếu có thư viện
    if has_pyzbar and decode is not None:
        try:
            barcodes = decode(gray)
            if barcodes:
                return barcodes[0].data.decode("utf-8"), barcodes[0].type
                
            # Tăng cường độ tương phản (CLAHE) nếu ảnh bị mờ/lóa sáng
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            enhanced = clahe.apply(gray)
            barcodes = decode(enhanced)
            if barcodes:
                return barcodes[0].data.decode("utf-8"), barcodes[0].type
        except Exception:
            pass

    # 3. Fallback sang OpenCV Barcode & QR code detector
    if barcode_detector is not None:
        try:
            ret, texts, types, _ = barcode_detector.detectAndDecodeWithType(gray)
            if ret:
                for t, tp in zip(texts, types):
                    if t:
                        return t, tp
        except Exception:
            pass

    if qr_detector is not None:
        try:
            qr_text, _, _ = qr_detector.detectAndDecode(gray)
            if qr_text:
                return qr_text, "QRCODE"
        except Exception:
            pass

    return None, None

def lookup_lottemart_product(sku: str, store_code: str = "nsg") -> Optional[Dict[str, Any]]:
    """
    Tra cứu sản phẩm từ Lotte Mart theo SKU, tự động tìm quy cách liên quan
    (sữa lẻ, sữa lốc, thùng) và chuyển đổi sang chuẩn ProductRequestDTO của WMS.
    Dành riêng cho tính năng Tạo sản phẩm để tránh nhập thủ công.
    """
    try:
        active_scraper = scraper if store_code == "nsg" else LotteMartScraper(store_code=store_code)
        raw_product = active_scraper.fetch_product_by_sku(sku, find_units=True)
        if raw_product:
            product = transform_to_schema(raw_product)
            # Tự động kiểm tra và tạo mới categories & unit trong DB nếu chưa có
            product = sync_product_categories_and_units(product, raw_product)
            return product
    except Exception as e:
        logger.error(f"Lỗi khi tra cứu Lotte Mart cho SKU {sku}: {e}")
    return None

@app.websocket("/ws/scan")
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket dành riêng cho POS và quét mã thông thường.
    CHỈ giải mã barcode và trả về code siêu tốc, KHÔNG cào dữ liệu Lotte Mart.
    """
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_bytes()
            nparr = np.frombuffer(data, np.uint8)
            frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            
            if frame is not None:
                barcode_data, barcode_type = decode_barcode(frame)
                if barcode_data:
                    # Gửi kết quả ngay lập tức cho POS (không cào Lotte Mart)
                    await websocket.send_json({
                        "status": "SUCCESS",
                        "code": barcode_data,
                        "type": barcode_type
                    })
    except WebSocketDisconnect:
        pass

def extract_sku(raw: str) -> str:
    """
    Trích xuất mã SKU / Barcode từ chuỗi quét được.
    Hỗ trợ xử lý trường hợp mã quét là URL (ví dụ: https://maqr.vn/#/848140612516, https://icheck.vn/...)
    """
    if not raw:
        return ""
    raw = raw.strip()
    if "http://" in raw or "https://" in raw or "/" in raw or "#" in raw:
        # 1. Ưu tiên tìm chuỗi số mã vạch chuẩn (8 - 14 chữ số như EAN-13, UPC-A, GTIN)
        matches = re.findall(r'\b\d{8,14}\b', raw)
        if matches:
            return matches[-1]
        # 2. Hoặc lấy phần tử cuối cùng sau các ký tự phân tách /, #, ?, &
        parts = [p for p in re.split(r'[/_#?&=]+', raw) if p]
        if parts:
            return parts[-1]
    return raw

@app.get("/api/products/lookup/{sku:path}")
async def lookup_sku(sku: str, store: str = Query("nsg", description="Mã chi nhánh Lotte Mart")):
    """
    API REST dành riêng cho TRANG TẠO SẢN PHẨM:
    Nhập mã SKU -> Cào dữ liệu từ Lotte Mart -> Trả về JSON chuẩn ProductRequestDTO
    để React tự động điền form (Tên, Mô tả, Đơn vị lẻ/lốc/thùng, Thông số, Tùy chọn).
    Hỗ trợ tự động bóc tách SKU nếu quét mã QR chứa URL (ví dụ: https://maqr.vn/#/848140612516).
    """
    clean_sku = extract_sku(sku)
    logger.info(f"🔍 [Tạo sản phẩm] Đang cào dữ liệu Lotte Mart cho SKU: {clean_sku} (chuỗi gốc: {sku})")
    product = lookup_lottemart_product(clean_sku, store_code=store)
    if not product:
        return {
            "status": "NOT_FOUND",
            "message": f"Không tìm thấy sản phẩm trên Lotte Mart cho mã SKU '{clean_sku}'",
            "product": None,
            "extractedSku": clean_sku
        }
    logger.info(f"✅ [Tạo sản phẩm] Cào thành công: {product['name']}")
    return {
        "status": "SUCCESS",
        "product": product,
        "extractedSku": clean_sku
    }

@app.post("/scan-test")
async def scan_test(file: UploadFile = File(...)):
    contents = await file.read()
    nparr = np.frombuffer(contents, np.uint8)
    image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if image is None:
        return {"status": "ERROR", "message": "Không đọc được file ảnh"}
    code, barcode_type = decode_barcode(image)
    if code:
        return {
            "status": "SUCCESS", 
            "barcode": code, 
            "type": barcode_type
        }
    return {"status": "NOT_FOUND", "message": "Không tìm thấy mã vạch trong ảnh"}