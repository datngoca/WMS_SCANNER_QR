import html
import re
from typing import Any, Dict, List, Optional, Tuple

def clean_html_description(raw_html: str) -> str:
    """
    Chuẩn hóa và làm sạch mô tả sản phẩm từ HTML của LOTTE Mart thành văn bản thuần có cấu trúc:
    - Loại bỏ các đoạn quảng cáo, chính sách giao hàng riêng của đối thủ (LOTTE Mart FAQ, hotline...)
    - Chuyển đổi các thẻ đoạn văn (<p>, <br>, </div>) thành dấu xuống dòng (\n\n, \n)
    - Chuyển đổi thẻ danh sách (<li>) thành gạch đầu dòng bullet (• )
    - Loại bỏ tất cả các thẻ tag HTML còn lại
    - Rút gọn các dòng trống liên tiếp
    """
    if not raw_html:
        return ""

    text = html.unescape(str(raw_html))

    # 1. Cắt bỏ đoạn quảng cáo / chính sách giao hàng riêng của Lotte Mart
    text = re.sub(r'<p[^>]*>\s*<strong>\s*Thông tin từ LOTTE MART:[\s\S]*$', '', text, flags=re.IGNORECASE)
    text = re.sub(r'<strong>\s*Thông tin từ LOTTE MART:[\s\S]*$', '', text, flags=re.IGNORECASE)
    text = re.sub(r'Thông tin từ LOTTE MART:[\s\S]*$', '', text, flags=re.IGNORECASE)
    text = re.sub(r'https?://(?:www\.)?lottemart\.vn[^\s<"]*', '', text, flags=re.IGNORECASE)

    # 2. Xử lý xuống dòng cho <br>, </p>, </div>
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>', '\n\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</div>', '\n', text, flags=re.IGNORECASE)

    # 3. Xử lý danh sách: chuyển <li> thành • 
    text = re.sub(r'<li[^>]*>', '• ', text, flags=re.IGNORECASE)
    text = re.sub(r'</li>', '\n', text, flags=re.IGNORECASE)

    # 4. Loại bỏ mọi thẻ HTML còn lại
    text = re.sub(r'<[^>]+>', '', text)

    # 5. Chuẩn hóa khoảng trắng & nhiều dòng trống liên tiếp
    lines = [line.strip() for line in text.split('\n')]
    cleaned_lines = []
    prev_blank = False
    for line in lines:
        if line:
            cleaned_lines.append(line)
            prev_blank = False
        else:
            if not prev_blank:
                cleaned_lines.append('')
                prev_blank = True

    return '\n'.join(cleaned_lines).strip()

def parse_unit_info(name: str) -> Tuple[str, float]:
    """
    Phân tích tên sản phẩm để xác định loại quy cách (lẻ, lốc, thùng) và hệ số quy đổi (exchangeValue).
    Ví dụ:
        'Lốc 4 Hộp Sữa Tươi 180ml' -> ('lốc', 4.0)
        'Thùng 24 Hộp Sữa Bắp 180ml' -> ('thùng', 24.0)
        'Sữa Tươi Tiệt Trùng Hộp 1L' -> ('lẻ', 1.0)
        'Bia Tiger Lon 330ml' -> ('lẻ', 1.0)
    """
    name_lower = name.lower()

    # 1. Kiểm tra thùng
    m_thung = re.search(r'\b(?:thùng|thung)\s*(\d+)\b', name_lower)
    if m_thung:
        return "thùng", float(m_thung.group(1))
    if "thùng" in name_lower or "thung" in name_lower:
        m_num = re.search(r'(\d+)\s*(?:lon|hộp|hop|chai|gói|goi|ly|bịch|bich)', name_lower)
        if m_num:
            return "thùng", float(m_num.group(1))
        return "thùng", 24.0

    # 2. Kiểm tra lốc
    m_loc = re.search(r'\b(?:lốc|loc)\s*(\d+)\b', name_lower)
    if m_loc:
        return "lốc", float(m_loc.group(1))
    if "lốc" in name_lower or "loc" in name_lower:
        m_num = re.search(r'(\d+)\s*(?:lon|hộp|hop|chai|gói|goi|ly|bịch|bich)', name_lower)
        if m_num:
            return "lốc", float(m_num.group(1))
        return "lốc", 4.0

    # 3. Mặc định là đơn vị lẻ
    return "lẻ", 1.0

def extract_price(raw: Dict[str, Any]) -> float:
    """
    Trích xuất giá tiền hiện hành (VND) từ dữ liệu sản phẩm.
    """
    price_obj = raw.get("price")
    if isinstance(price_obj, dict):
        vnd = price_obj.get("VND")
        if isinstance(vnd, dict):
            special = vnd.get("special_price")
            if isinstance(special, (int, float)) and special > 0:
                return float(special)
            price = vnd.get("price") or vnd.get("default")
            if isinstance(price, (int, float)):
                return float(price)
            if isinstance(price, str) and price.isdigit():
                return float(price)
    elif isinstance(price_obj, (int, float)):
        return float(price_obj)

    return 0.0

def extract_images(raw: Dict[str, Any]) -> Tuple[Optional[str], List[str], Optional[str]]:
    """
    Trích xuất ảnh chính (imageUrl), danh sách tất cả ảnh chất lượng cao (images),
    và ảnh thu nhỏ (thumbnailUrl).
    Tự động nâng cấp sang kích thước gốc (cache/0x0) nếu đang ở cache nhỏ.
    """
    images = []
    seen = set()

    def add_img(url: Optional[str], to_full_res: bool = True):
        if not url or not isinstance(url, str):
            return
        u = url.strip()
        if not u.startswith("http"):
            return
        if to_full_res:
            # Thay thế cache/300x300 hoặc cache/200x200 hoặc cache/75x75 thành cache/0x0 để lấy độ phân giải cao nhất
            u = re.sub(r'/cache/\d+x\d+/', '/cache/0x0/', u)
        if u not in seen:
            seen.add(u)
            images.append(u)

    # 1. Trích xuất từ media_gallery (big)
    media = raw.get("media_gallery") or {}
    if isinstance(media, dict):
        big_dict = media.get("big") or {}
        if isinstance(big_dict, dict):
            for k in sorted(big_dict.keys(), key=lambda x: int(x) if str(x).isdigit() else 999):
                add_img(big_dict[k], to_full_res=True)
        elif isinstance(big_dict, list):
            for u in big_dict:
                add_img(u, to_full_res=True)

    # 2. Trích xuất từ image_url
    raw_img = raw.get("image_url")
    if raw_img:
        add_img(raw_img, to_full_res=True)

    # 3. Trích xuất từ custom_attribute hoặc các trường khác
    custom = raw.get("custom_attribute") or {}
    for k in ["image", "small_image", "thumbnail"]:
        v = raw.get(k) or custom.get(k)
        if v and isinstance(v, str) and v.startswith("http"):
            add_img(v, to_full_res=True)

    main_image = images[0] if images else None
    thumb = raw.get("thumbnail_url") or (raw_img if raw_img else main_image)

    return main_image, images, thumb

def build_product_units(raw: Dict[str, Any], related_items: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """
    Xây dựng danh sách productUnits bao gồm cả sản phẩm chính và các quy cách liên quan (lẻ, lốc, thùng),
    kèm theo ảnh riêng của từng quy cách nếu có.
    """
    main_sku = str(raw.get("sku") or "").strip()
    all_items = [raw]
    if related_items:
        for r in related_items:
            if str(r.get("sku") or "").strip() != main_sku:
                all_items.append(r)

    unit_entries = []
    seen_skus = set()
    seen_exchange_values = set()

    for item in all_items:
        sku = str(item.get("sku") or "").strip()
        if not sku or sku in seen_skus:
            continue

        name = item.get("name", "")
        _, exchange_val = parse_unit_info(name)
        # Không bao giờ gộp 2 sản phẩm có cùng hệ số quy đổi (ví dụ 2 chai lẻ cùng exchangeValue=1.0)
        if exchange_val in seen_exchange_values:
            continue

        seen_skus.add(sku)
        seen_exchange_values.add(exchange_val)
        price = extract_price(item)
        barcode = str(item.get("barcode") or sku)
        unit_img, _, _ = extract_images(item)

        unit_entries.append({
            "sku": sku,
            "barcode": barcode,
            "exchangeValue": exchange_val,
            "price": price,
            "name": name,
            "imageUrl": unit_img
        })

    # Nếu sản phẩm ban đầu là Lốc (ví dụ: Lốc 4 hộp) mà không có mã lẻ riêng trên Lotte Mart,
    # tự động bổ sung đơn vị cơ sở (Hộp/Lon lẻ) với exchangeValue = 1.0
    has_base = any(u["exchangeValue"] == 1.0 for u in unit_entries)
    if not has_base and unit_entries:
        min_unit = min(unit_entries, key=lambda x: x["exchangeValue"])
        est_price = round(min_unit["price"] / min_unit["exchangeValue"]) if min_unit["exchangeValue"] > 0 else 0
        unit_entries.append({
            "sku": f"{min_unit['sku']}-LE",
            "barcode": f"{min_unit['barcode']}-LE",
            "exchangeValue": 1.0,
            "price": float(est_price),
            "name": f"{min_unit['name']} (Lẻ)",
            "imageUrl": min_unit.get("imageUrl")
        })

    # Sắp xếp theo exchangeValue tăng dần: Lẻ (1.0) -> Lốc (4.0/6.0) -> Thùng (24.0/48.0)
    unit_entries.sort(key=lambda x: x["exchangeValue"])

    product_units = []
    for idx, u in enumerate(unit_entries, start=1):
        product_units.append({
            "sku": u["sku"],
            "barcode": u["barcode"],
            "unitId": idx,
            "exchangeValue": u["exchangeValue"],
            "price": u["price"],
            "isBaseUnit": (idx == 1),
            "imageUrl": u.get("imageUrl")
        })

    return product_units


def extract_variant_group_and_label(name: str, brand: Optional[str] = None) -> Tuple[str, str]:
    """
    Sinh mã nhóm biến thể (variantGroup, VD: 'DASANI', 'PEPSI') và nhãn phân loại ngắn (variantLabel, VD: 'Chai 510ml', 'Zero Calo 320ml').
    """
    clean_name = (name or "").strip()
    low = clean_name.lower()

    # 1. Tạo nhãn phân loại ngắn từ hương vị + dung tích
    parts: List[str] = []
    flavor_patterns = [
        (r'zero\s*calo|không\s*calo', 'Zero Calo'),
        (r'không\s*đường|khong\s*duong', 'Không đường'),
        (r'ít\s*đường|it\s*duong', 'Ít đường'),
        (r'có\s*đường|co\s*duong', 'Có đường'),
        (r'vị\s*chanh|chanh', 'Vị chanh'),
        (r'vị\s*dâu|dâu', 'Vị dâu'),
        (r'vị\s*cam|cam', 'Vị cam'),
        (r'socola|chocolate', 'Socola'),
        (r'nguyên\s*bản', 'Nguyên bản'),
        (r'light', 'Light'),
    ]
    for pat, label in flavor_patterns:
        if re.search(pat, low):
            parts.append(label)
            break

    vol_m = re.search(r'(\d+(?:[.,]\d+)?\s*(?:ml|lít|lit|l|kg|gr|g))\b', clean_name, flags=re.IGNORECASE)
    if vol_m:
        parts.append(vol_m.group(1).replace(" ", ""))

    variant_label = " · ".join(parts) if parts else clean_name[:40]

    # 2. Tạo variantGroup chuẩn hóa (UPPER-ASCII) từ tên cốt lõi bỏ dung tích & hương vị
    base = re.sub(r'\b(?:thùng|thung|lốc|loc)\s*\d*\b', '', clean_name, flags=re.IGNORECASE)
    base = re.sub(r'\b\d+(?:[.,]\d+)?\s*(?:ml|lít|lit|l|kg|gr|g)\b', '', base, flags=re.IGNORECASE)
    base = re.sub(r'\b(?:lon|chai|hộp|hop|gói|goi|ly|bịch|bich|zero|calo|không|đường|ít|có|vị|chanh|dâu|cam)\b', '', base, flags=re.IGNORECASE)
    base = re.sub(r'\s+', ' ', base).strip()
    if not base and brand:
        base = str(brand).strip()

    # ASCII slug uppercase
    import unicodedata
    slug = base.replace('đ', 'd').replace('Đ', 'D')
    slug = ''.join(c for c in unicodedata.normalize('NFD', slug) if unicodedata.category(c) != 'Mn')
    slug = re.sub(r'[^a-zA-Z0-9]+', '-', slug).strip('-').upper()[:60]
    return slug or "DEFAULT", variant_label


def build_related_variants(
    raw: Dict[str, Any],
    related_variants: Optional[List[Dict[str, Any]]],
    variant_group: str,
) -> List[Dict[str, Any]]:
    """
    Chuyển danh sách biến thể cùng dòng (VD: Pepsi Zero Calo, Dasani 1.5L...) sang cấu trúc có ảnh riêng,
    tên phân loại ngắn, giá bán và SKU để React hiển thị cho người dùng tick chọn tạo nhanh.
    """
    if not related_variants:
        return []

    main_sku = str(raw.get("sku") or "").strip()
    brand = (raw.get("custom_attribute") or {}).get("brand") or raw.get("brand")
    out: List[Dict[str, Any]] = []
    seen = {main_sku}

    for v in related_variants:
        v_sku = str(v.get("sku") or "").strip()
        if not v_sku or v_sku in seen:
            continue
        seen.add(v_sku)
        v_name = str(v.get("name") or "").strip()
        _, v_label = extract_variant_group_and_label(v_name, brand)
        v_img, _, _ = extract_images(v)
        v_price = extract_price(v)
        out.append({
            "sku": v_sku,
            "barcode": str(v.get("barcode") or v_sku),
            "name": v_name,
            "variantGroup": variant_group,
            "variantLabel": v_label,
            "price": v_price,
            "imageUrl": v_img,
            "exchangeValue": 1.0,
        })

    return out

def transform_to_schema(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Chuyển đổi dữ liệu thô từ Lotte Mart thành JSON Schema chuẩn theo ProductRequestDTO của WMS.
    Tự động điền đầy đủ cả các quy cách lẻ và lốc/thùng vào productUnits.
    """
    sku = str(raw.get("sku") or "").strip()
    name = str(raw.get("name") or "").strip()

    # 1. Categories: Danh sách ID danh mục dạng int/long
    category_ids: List[int] = []
    raw_cats = raw.get("category_ids") or raw.get("categories") or []
    if isinstance(raw_cats, list):
        for c in raw_cats:
            if isinstance(c, dict) and "id" in c:
                try:
                    category_ids.append(int(c["id"]))
                except (ValueError, TypeError):
                    pass
            elif str(c).isdigit():
                category_ids.append(int(c))
            elif isinstance(c, (int, float)):
                category_ids.append(int(c))

    # 2. Description: Mô tả chi tiết (chuẩn hóa sạch thẻ HTML và link rác)
    raw_desc = (
        raw.get("description")
        or raw.get("short_description")
        or (raw.get("custom_attribute") or {}).get("short_description")
        or ""
    )
    description = clean_html_description(raw_desc)

    # 3. Product Units: Đơn vị sản phẩm (hỗ trợ cả lẻ, lốc, thùng)
    related_units = raw.get("_related_units")
    product_units = build_product_units(raw, related_units)

    # 4. Specs & DetailedSpecs: Trích xuất từ custom_attribute và thông số
    custom_attr = raw.get("custom_attribute") or {}
    specs: List[Dict[str, str]] = []
    detailed_specs: List[Dict[str, Any]] = []

    general_items: List[Dict[str, str]] = []
    packaging_items: List[Dict[str, str]] = []
    usage_items: List[Dict[str, str]] = []

    # Thương hiệu
    brand = custom_attr.get("brand") or raw.get("brand")
    if brand and str(brand).strip() and str(brand).strip().lower() != "no":
        item = {"label": "Thương hiệu", "value": str(brand).strip()}
        specs.append(item)
        general_items.append(item)

    # Xuất xứ
    origin = custom_attr.get("country_of_manufacture") or raw.get("country_of_manufacture")
    if origin and str(origin).strip() and str(origin).strip().lower() != "no":
        item = {"label": "Xuất xứ", "value": str(origin).strip()}
        specs.append(item)
        general_items.append(item)

    # Nhà cung cấp / Sản xuất
    vendor = custom_attr.get("vendor") or custom_attr.get("ec_vendor_description") or raw.get("vendor")
    if vendor and str(vendor).strip() and str(vendor).strip().lower() != "no":
        item = {"label": "Nhà sản xuất / Nhà cung cấp", "value": str(vendor).strip()}
        specs.append(item)
        general_items.append(item)

    # Đơn vị tính
    unit = custom_attr.get("unit") or raw.get("unit")
    if unit and str(unit).strip() and str(unit).strip().lower() != "no":
        item = {"label": "Đơn vị tính", "value": str(unit).strip()}
        specs.append(item)
        packaging_items.append(item)

    # Khối lượng / Trọng lượng
    weight = custom_attr.get("weight") or raw.get("weight")
    if weight and str(weight).strip() and str(weight).strip().lower() != "no":
        weight_str = f"{weight} g" if str(weight).isdigit() else str(weight)
        item = {"label": "Khối lượng", "value": weight_str}
        specs.append(item)
        packaging_items.append(item)

    # Kích thước
    h = custom_attr.get("size_horizontal")
    v = custom_attr.get("size_vertical")
    ht = custom_attr.get("size_height")
    if h and v and ht:
        item = {"label": "Kích thước (D x R x C)", "value": f"{h} x {v} x {ht} cm"}
        specs.append(item)
        packaging_items.append(item)

    # Hạn sử dụng
    usage_duration = custom_attr.get("usage_duration")
    if usage_duration and str(usage_duration).strip() and str(usage_duration).strip().lower() != "no":
        item = {"label": "Hạn sử dụng", "value": str(usage_duration).strip()}
        specs.append(item)
        usage_items.append(item)

    # Hướng dẫn sử dụng
    usage_notes = custom_attr.get("usage_notes")
    if usage_notes and str(usage_notes).strip() and str(usage_notes).strip().lower() != "no":
        item = {"label": "Hướng dẫn sử dụng", "value": str(usage_notes).strip()}
        specs.append(item)
        usage_items.append(item)

    # Lưu ý bảo quản
    storage = custom_attr.get("storage_precautions")
    if storage and str(storage).strip() and str(storage).strip().lower() != "no":
        item = {"label": "Bảo quản", "value": str(storage).strip()}
        specs.append(item)
        usage_items.append(item)

    # Đưa vào detailedSpecs theo nhóm
    if general_items:
        detailed_specs.append({"groupName": "Thông tin chung", "items": general_items})
    if packaging_items:
        detailed_specs.append({"groupName": "Quy cách & Kích thước", "items": packaging_items})
    if usage_items:
        detailed_specs.append({"groupName": "Sử dụng & Bảo quản", "items": usage_items})

    # 5. Options: Tùy chọn (configurable hoặc bundle)
    options: List[Dict[str, Any]] = []

    bundle_options = raw.get("bundle_options")
    if isinstance(bundle_options, list):
        for b_opt in bundle_options:
            b_name = b_opt.get("title") or "Tùy chọn"
            b_type = b_opt.get("type") or "select"
            b_values = []
            for opt in b_opt.get("options", []):
                val_label = opt.get("title") or opt.get("sku") or "Mặc định"
                val_code = opt.get("sku") or str(opt.get("selection_id") or opt.get("product_id") or "")
                b_values.append({"label": str(val_label), "value": str(val_code)})
            if b_values:
                options.append({"name": str(b_name), "type": str(b_type), "values": b_values})

    conf_options = raw.get("configurable_options")
    if isinstance(conf_options, list):
        for c_opt in conf_options:
            c_name = c_opt.get("label") or c_opt.get("attribute_code") or "Tùy chọn"
            c_values = []
            for val in c_opt.get("values", []):
                val_label = val.get("label") or val.get("default_label") or ""
                val_code = str(val.get("value_index") or "")
                c_values.append({"label": str(val_label), "value": str(val_code)})
    # 6. Images: Trích xuất ảnh chính chất lượng cao và danh sách toàn bộ ảnh gallery
    main_image, all_images, thumbnail = extract_images(raw)

    # 7. Variant Group & Related Variants (Phân loại cùng dòng có ảnh riêng)
    variant_group, variant_label = extract_variant_group_and_label(name, brand)
    related_variants = build_related_variants(
        raw,
        raw.get("_related_variants"),
        variant_group,
    )

    return {
        "sku": sku,
        "name": name,
        "variantGroup": variant_group,
        "variantLabel": variant_label,
        "imageUrl": main_image,
        "images": all_images,
        "thumbnailUrl": thumbnail,
        "categories": category_ids,
        "description": description,
        "productUnits": product_units,
        "relatedVariants": related_variants,
        "specs": specs,
        "detailedSpecs": detailed_specs,
        "options": options
    }
