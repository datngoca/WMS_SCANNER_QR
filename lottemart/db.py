import os
import re
import unicodedata
import logging
from typing import Any, Dict, List, Optional, Tuple
import pymysql

logger = logging.getLogger("WMS_DB_RESOLVER")

# Cấu hình kết nối MySQL (đồng bộ với Spring Boot application.properties)
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.getenv("DB_USER", "datngoc")
DB_PASSWORD = os.getenv("DB_PASSWORD", "020503")
DB_NAME = os.getenv("DB_NAME", "wms")

def get_connection():
    """
    Tạo kết nối mới tới cơ sở dữ liệu MySQL của WMS.
    """
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True
    )

def to_slug(input_str: Optional[str]) -> str:
    """
    Chuyển đổi chuỗi tiếng Việt thành slug chuẩn không dấu,
    tương đương logic com.datngoc.wms.utils.StringUtils.toSlug trong Spring Boot.
    """
    if not input_str:
        return ""
    # Chuyển đ, Đ
    text = input_str.replace('đ', 'd').replace('Đ', 'd')
    # Bỏ dấu tiếng Việt qua NFD
    nfd = unicodedata.normalize('NFD', text)
    text = ''.join(c for c in nfd if unicodedata.category(c) != 'Mn')
    text = text.lower().strip()
    # Thay khoảng trắng thành gạch ngang
    text = re.sub(r'\s+', '-', text)
    # Loại bỏ ký tự đặc biệt
    text = re.sub(r'[^a-z0-9-]', '', text)
    return text

def clean_category_path(category_full_path: List[str]) -> List[str]:
    """
    Lọc bỏ các danh mục ảo, khuyến mãi từ Lotte Mart và chọn nhánh danh mục sản phẩm sâu nhất.
    Ví dụ:
        ['THỰC PHẨM KHÔ', 'THỰC PHẨM KHÔ / Đồ Uống', 'THỰC PHẨM KHÔ / Đồ Uống / Nước Ngọt', 'Virtual cat']
        -> ['THỰC PHẨM KHÔ', 'Đồ Uống', 'Nước Ngọt']
    """
    if not category_full_path:
        return []

    # Các từ khóa danh mục ảo hoặc khuyến mãi cần bỏ qua
    ignored_keywords = [
        "virtual cat", "special categories", "best", "khuyến mãi", "khuyen mai",
        "giao 60 phút", "giao 60 phut", "hot deals", "top deals", "hàng mới",
        "hang moi", "bán chạy", "ban chay"
    ]

    valid_paths = []
    for p in category_full_path:
        if not p or not isinstance(p, str):
            continue
        p_lower = p.lower()
        if any(kw in p_lower for kw in ignored_keywords):
            continue
        valid_paths.append(p)

    if not valid_paths:
        return []

    # Chọn đường dẫn có nhiều cấp bậc nhất (nhiều dấu ' / ' nhất)
    longest_path = max(valid_paths, key=lambda x: len(x.split(" / ")))
    segments = [s.strip() for s in longest_path.split(" / ") if s.strip()]
    return segments

def resolve_or_create_categories(category_full_path: List[str]) -> List[int]:
    """
    Kiểm tra và tự động tạo cây danh mục trong bảng `categories` nếu chưa tồn tại.
    Trả về danh sách ID danh mục tương ứng (ID lá ở cuối cùng).
    """
    segments = clean_category_path(category_full_path)
    if not segments:
        return []

    category_ids = []
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            parent_id: Optional[int] = None
            parent_path: str = ""
            parent_depth: int = 0

            for level, cat_name in enumerate(segments):
                # 1. Kiểm tra danh mục đã tồn tại trong DB chưa (theo tên)
                cur.execute(
                    "SELECT id, name, parent_id, path, depth FROM categories WHERE LOWER(name) = LOWER(%s) LIMIT 1",
                    (cat_name,)
                )
                existing = cur.fetchone()

                if existing:
                    current_id = existing["id"]
                    parent_id = current_id
                    parent_path = existing["path"] or ""
                    parent_depth = existing["depth"] or 0
                    category_ids.append(current_id)
                    logger.info("Category '%s' already exists with ID %s", cat_name, current_id)
                else:
                    # 2. Chưa có -> INSERT mới theo đúng cấu trúc cây của Spring Boot
                    slug = to_slug(cat_name)
                    # Tính path và depth theo parent
                    if parent_id is None:
                        current_path = ""
                        current_depth = 0
                    else:
                        current_path = f"{parent_path}{parent_id}/"
                        current_depth = parent_depth + 1

                    cur.execute(
                        """
                        INSERT INTO categories (name, slug, description, parent_id, path, depth, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, NOW(), NOW())
                        """,
                        (
                            cat_name,
                            slug,
                            "Tự động tạo từ Lotte Mart Scraper",
                            parent_id,
                            current_path,
                            current_depth
                        )
                    )
                    current_id = cur.lastrowid
                    category_ids.append(current_id)
                    logger.info("Created new Category '%s' with ID %s (parent_id: %s, path: '%s', depth: %s)",
                                cat_name, current_id, parent_id, current_path, current_depth)

                    parent_id = current_id
                    parent_path = current_path
                    parent_depth = current_depth

        conn.close()
    except Exception as e:
        logger.error("Error resolving/creating categories: %s", e)

    return category_ids

def detect_unit_name_and_code(item_name: str, exchange_value: float, specs: Optional[List[Dict[str, str]]] = None) -> Tuple[str, str]:
    """
    Nhận diện tên và mã đơn vị tính từ tên sản phẩm, hệ số quy đổi và thông số specs.
    Ví dụ:
        - 'Nước Ngọt PEPSI Lon 320ml' (exchangeValue=1.0) -> ('Lon', 'lon')
        - 'Sữa Tươi Tiệt Trùng Hộp 180ml' (exchangeValue=1.0) -> ('Hộp', 'hop')
        - 'Lốc 6 Lon PEPSI 320ml' (exchangeValue=6.0) -> ('Lốc', 'loc')
        - 'Thùng 24 Lon PEPSI 320ml' (exchangeValue=24.0) -> ('Thùng', 'thung')
    """
    name_lower = (item_name or "").lower()

    # 1. Đơn vị quy cách lớn (Lốc / Thùng / Vỉ)
    if exchange_value > 1.0:
        if "thùng" in name_lower or "thung" in name_lower or exchange_value >= 12.0:
            return "Thùng", "thung"
        if "lốc" in name_lower or "loc" in name_lower or exchange_value in (4.0, 6.0, 8.0, 10.0):
            return "Lốc", "loc"
        if "vỉ" in name_lower or "vi" in name_lower:
            return "Vỉ", "vi"
        if "hộp" in name_lower or "hop" in name_lower:
            return "Hộp", "hop"
        # Mặc định theo hệ số
        return ("Thùng", "thung") if exchange_value >= 12.0 else ("Lốc", "loc")

    # 2. Đơn vị cơ sở (exchangeValue == 1.0)
    keywords = [
        (r'\blon\b', "Lon", "lon"),
        (r'\bchai\b', "Chai", "chai"),
        (r'\bhộp\b|\bhop\b', "Hộp", "hop"),
        (r'\bgói\b|\bgoi\b', "Gói", "goi"),
        (r'\bbịch\b|\bbich\b', "Bịch", "bich"),
        (r'\bly\b', "Ly", "ly"),
        (r'\bhũ\b|\bhu\b', "Hũ", "hu"),
        (r'\btúi\b|\btui\b', "Túi", "tui"),
        (r'\bcây\b|\bcay\b', "Cây", "cay"),
        (r'\bkhay\b', "Khay", "khay"),
        (r'\bbình\b|\bbinh\b', "Bình", "binh"),
        (r'\bkg\b|\bkilogram\b', "Kilogram", "kg"),
        (r'\bgram\b|\bg\b', "Gram", "g"),
        (r'\bcái\b|\bcai\b', "Cái", "cai"),
    ]

    for pattern, u_name, u_code in keywords:
        if re.search(pattern, name_lower):
            return u_name, u_code

    # 3. Kiểm tra specs nếu có
    if specs:
        for s in specs:
            if s.get("label") == "Đơn vị tính":
                val = (s.get("value") or "").strip()
                if val.upper() == "EA":
                    return "Cái", "cai"
                if val:
                    code = to_slug(val)
                    return val.capitalize(), code

    return "Cái", "cai"

def resolve_or_create_unit(unit_name: str, unit_code: Optional[str] = None) -> int:
    """
    Kiểm tra và tự động tạo đơn vị tính trong bảng `unit` nếu chưa tồn tại.
    Trả về `unit.id` thực tế trong database.
    """
    name_clean = unit_name.strip()
    code_clean = (unit_code or to_slug(name_clean)).strip().lower()

    try:
        conn = get_connection()
        with conn.cursor() as cur:
            # 1. Kiểm tra tồn tại theo tên hoặc code
            cur.execute(
                "SELECT id, name, code FROM unit WHERE LOWER(name) = LOWER(%s) OR LOWER(code) = LOWER(%s) LIMIT 1",
                (name_clean, code_clean)
            )
            existing = cur.fetchone()

            if existing:
                unit_id = existing["id"]
                logger.info("Unit '%s' (%s) already exists with ID %s", name_clean, code_clean, unit_id)
                conn.close()
                return unit_id

            # 2. Chưa có -> INSERT mới
            cur.execute(
                """
                INSERT INTO unit (name, code, description, created_at, updated_at)
                VALUES (%s, %s, %s, NOW(), NOW())
                """,
                (
                    name_clean,
                    code_clean,
                    "Tự động tạo từ Lotte Mart Scraper"
                )
            )
            unit_id = cur.lastrowid
            logger.info("Created new Unit '%s' (%s) with ID %s", name_clean, code_clean, unit_id)
            conn.close()
            return unit_id
    except Exception as e:
        logger.error("Error resolving/creating unit '%s': %s", name_clean, e)
        # Fallback: trả về 1 nếu gặp lỗi kết nối DB
        return 1

def sync_product_categories_and_units(product_data: Dict[str, Any], raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Đồng bộ dữ liệu sản phẩm cào được với cơ sở dữ liệu WMS:
    1. Kiểm tra & tạo mới Categories trong bảng `categories`, gán ID thực tế vào `product_data['categories']`.
    2. Kiểm tra & tạo mới Units trong bảng `unit`, gán `unitId` thực tế vào từng phần tử của `product_data['productUnits']`.
    """
    if not product_data:
        return product_data

    # 1. Đồng bộ Categories
    raw_full_path = raw_data.get("category_full_path") or []
    cat_ids = resolve_or_create_categories(raw_full_path)
    if cat_ids:
        # Gán ID danh mục lá (hoặc toàn bộ chuỗi danh mục)
        # TreeSelect trên giao diện thường nhận danh mục lá cụ thể
        leaf_id = cat_ids[-1]
        product_data["categories"] = [leaf_id]
        logger.info("Assigned categories %s (leaf: %s) to product '%s'", cat_ids, leaf_id, product_data.get("name"))

    # 2. Đồng bộ ProductUnits
    product_units = product_data.get("productUnits") or []
    specs = product_data.get("specs") or []

    for pu in product_units:
        item_name = pu.get("name") or product_data.get("name") or ""
        exchange_val = float(pu.get("exchangeValue") or 1.0)

        u_name, u_code = detect_unit_name_and_code(item_name, exchange_val, specs)
        real_unit_id = resolve_or_create_unit(u_name, u_code)

        pu["unitId"] = real_unit_id
        pu["unitName"] = u_name
        pu["unitCode"] = u_code

    # 3. Đồng bộ đơn vị tính cho từng biến thể cùng dòng (relatedVariants)
    for rv in product_data.get("relatedVariants") or []:
        rv_name = rv.get("name") or ""
        u_name, u_code = detect_unit_name_and_code(rv_name, 1.0, specs)
        real_unit_id = resolve_or_create_unit(u_name, u_code)
        rv["unitId"] = real_unit_id
        rv["unitName"] = u_name
        rv["unitCode"] = u_code
        if cat_ids:
            rv["categories"] = [cat_ids[-1]]

    return product_data
