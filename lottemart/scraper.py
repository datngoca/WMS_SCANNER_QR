import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple, Union
import urllib.request
import urllib.error

logger = logging.getLogger(__name__)

class LotteMartScraper:
    """
    Client tương tác trực tiếp với API của LOTTE Mart Việt Nam (lottemart.vn).
    Hỗ trợ tra cứu theo SKU, lấy thông tin chi tiết và tự động tìm các quy cách
    liên quan (sữa lẻ, sữa lốc, thùng, lon lẻ...) để đưa vào productUnits.
    """

    BASE_URL = "https://www.lottemart.vn"
    DEFAULT_HEADERS = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    }

    # Danh sách các thương hiệu phổ biến để đối chiếu chính xác
    KNOWN_BRANDS = [
        "vinamilk", "th true milk", "th true tea", "th", "dutch lady", "cô gái hà lan",
        "milo", "nestle", "lof", "kun", "dalat milk", "meiji", "nutifood", "vpmilk",
        "coca cola", "cocacola", "coca", "pepsi", "7up", "mirinda", "aquafina",
        "dasani", "lavie", "la vie", "satori", "sapuwa", "vĩnh hảo", "vinh hao",
        "evian", "pocari", "revive", "sting", "red bull", "redbull", "sprite", "fanta",
        "twister", "fuzetea", "c2", "number 1", "dr thanh", "oishi", "orion", "kinh đô",
        "kinh do", "one one", "cosy", "solite", "omo", "ariel", "downy", "comfort", "sunlight",
        "tiger", "heineken", "bia sài gòn", "bia saigon", "sabeco", "habeco", "sapporo", "tuborg",
        "chinsu", "chin su", "maggi", "knorr", "omachi", "hảo hảo", "hao hao",
        "pantene", "clear", "head & shoulders", "sunsilk", "dove", "lifebuoy"
    ]

    def __init__(self, store_code: str = "nsg", locale: str = "vi", timeout: int = 15):
        self.store_code = store_code
        self.locale = locale
        self.timeout = timeout

    @property
    def api_prefix(self) -> str:
        return f"{self.BASE_URL}/v1/p/mart/es/{self.locale}_{self.store_code}"

    def search_by_skus(self, skus: List[str], limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Tìm kiếm danh sách sản phẩm theo danh sách mã SKU qua facet_filters.
        """
        if not skus:
            return []

        url = f"{self.api_prefix}/products/search"
        clean_skus = [str(s).strip() for s in skus if str(s).strip()]
        if not clean_skus:
            return []

        payload = {
            "limit": limit or len(clean_skus),
            "offset": 1,
            "facet_filters": {
                "sku": clean_skus
            }
        }

        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=self.DEFAULT_HEADERS,
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("data", {}).get("items", [])
        except urllib.error.HTTPError as e:
            logger.error("HTTP Error %s searching SKUs: %s", e.code, e.reason)
            return []
        except Exception as e:
            logger.error("Error searching SKUs: %s", e)
            return []

    def search_by_query(self, query: str, limit: int = 15) -> List[Dict[str, Any]]:
        """
        Tìm kiếm sản phẩm theo từ khóa văn bản (dùng để tìm quy cách lẻ, lốc, thùng).
        """
        url = f"{self.api_prefix}/products/search"
        payload = {
            "limit": limit,
            "offset": 1,
            "where": {
                "query": query
            }
        }
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=self.DEFAULT_HEADERS,
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("data", {}).get("items", [])
        except Exception as e:
            logger.error("Error searching by query '%s': %s", query, e)
            return []

    def get_product_detail(self, product_id: Union[int, str]) -> Optional[Dict[str, Any]]:
        """
        Lấy thông tin chi tiết của sản phẩm qua product_id.
        """
        url = f"{self.api_prefix}/products/{product_id}/detail"
        try:
            req = urllib.request.Request(url, headers=self.DEFAULT_HEADERS, method="GET")
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("data")
        except urllib.error.HTTPError as e:
            logger.error("HTTP Error %s getting detail ID %s: %s", e.code, product_id, e.reason)
            return None
        except Exception as e:
            logger.error("Error getting detail for ID %s: %s", product_id, e)
            return None

    def find_related_packaging_units(self, product: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Phân tách rõ ràng:
        1. packaging_units: cùng 1 sản phẩm/hương vị/dung tích nhưng KHÁC quy cách đóng gói (lẻ, lốc, thùng).
        2. sibling_variants: các phân loại / biến thể cùng dòng (VD: Pepsi Zero Calo vs Pepsi Thường, Dasani 1.5L vs 510ml) có đơn vị lẻ (exchangeValue == 1).
        """
        name = product.get("name", "")
        sku = str(product.get("sku") or "")
        brand = (product.get("custom_attribute") or {}).get("brand") or product.get("brand")

        base_name = self._clean_base_name(name)
        broad_name = self._clean_broad_line_name(name)
        if not base_name and not broad_name:
            return [], []

        candidates: List[Dict[str, Any]] = []
        seen_raw = {sku}

        for q in dict.fromkeys(q for q in [base_name, broad_name] if q):
            for c in self.search_by_query(q, limit=15):
                c_sku = str(c.get("sku") or "")
                if c_sku and c_sku not in seen_raw:
                    candidates.append(c)
                    seen_raw.add(c_sku)

        packaging_units: List[Dict[str, Any]] = []
        sibling_variants: List[Dict[str, Any]] = []

        is_orig_pack = bool(re.search(r'\b(?:thùng|thung|lốc|loc)\b', name.lower()))

        for c in candidates:
            c_name = c.get("name", "")
            c_low = c_name.lower()
            is_cand_pack = bool(re.search(r'\b(?:thùng|thung|lốc|loc)\b', c_low))

            if self._is_exact_same_product(name, c_name, brand):
                # Chỉ đưa vào productUnits nếu KHÁC cấp đóng gói (lẻ <-> lốc/thùng)
                if is_orig_pack != is_cand_pack or (is_orig_pack and is_cand_pack):
                    packaging_units.append(c)
                else:
                    # Cùng tên/dung tích, cùng là lẻ (exchangeValue=1) nhưng khác SKU -> biến thể / mẫu khác
                    sibling_variants.append(c)
            elif not is_cand_pack and self._is_same_product_line(name, c_name, brand):
                # Khác hương vị hoặc khác dung tích, là đơn vị bán lẻ -> biến thể cùng dòng
                sibling_variants.append(c)

        return packaging_units, sibling_variants[:10]

    def fetch_product_by_sku(self, sku: str, find_units: bool = True) -> Optional[Dict[str, Any]]:
        """
        Tìm kiếm và lấy dữ liệu chi tiết của 1 sản phẩm theo SKU.
        Nếu find_units=True, tự động tách rõ quy cách đóng gói (lẻ/lốc/thùng) và biến thể cùng dòng (variants).
        """
        items = self.search_by_skus([sku])
        if not items:
            return None

        item = items[0]
        prod_id = item.get("id")
        if prod_id:
            detail = self.get_product_detail(prod_id)
            if detail:
                combined = {**item, **detail}
                if "custom_attribute" in detail and detail["custom_attribute"]:
                    combined["custom_attribute"] = detail["custom_attribute"]
                item = combined

        if find_units:
            related_units, related_variants = self.find_related_packaging_units(item)
            item["_related_units"] = related_units
            item["_related_variants"] = related_variants

        return item

    def fetch_products_by_skus(self, skus: List[str], find_units: bool = True) -> List[Dict[str, Any]]:
        """
        Lấy dữ liệu chi tiết cho danh sách nhiều SKU.
        """
        items = self.search_by_skus(skus)
        results = []
        for item in items:
            prod_id = item.get("id")
            if prod_id:
                detail = self.get_product_detail(prod_id)
                if detail:
                    combined = {**item, **detail}
                    if "custom_attribute" in detail and detail["custom_attribute"]:
                        combined["custom_attribute"] = detail["custom_attribute"]
                    item = combined

            if find_units:
                related_units, related_variants = self.find_related_packaging_units(item)
                item["_related_units"] = related_units
                item["_related_variants"] = related_variants

            results.append(item)
        return results

    @classmethod
    def _clean_base_name(cls, name: str) -> str:
        """Loại bỏ các từ khóa quy cách đóng gói để lấy tên cốt lõi của sản phẩm."""
        cleaned = re.sub(
            r'\b(?:thùng|thung|lốc|loc)\s*\d*\s*(?:hộp|hop|lon|chai|gói|goi|ly|bịch|bich)?\b',
            '',
            name,
            flags=re.IGNORECASE
        )
        cleaned = re.sub(r'\b(?:lon|hộp|hop|chai|gói|goi|ly|bịch|bich)\b', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\(.*?\)', '', cleaned)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned

    @classmethod
    def _clean_broad_line_name(cls, name: str) -> str:
        """Lấy tên dòng sản phẩm rộng hơn (bỏ dung tích & hương vị) để tìm các biến thể cùng dòng."""
        cleaned = cls._clean_base_name(name)
        cleaned = re.sub(r'\b\d+(?:[.,]\d+)?\s*(?:ml|l|lít|lit|g|gr|gram|kg)\b', '', cleaned, flags=re.IGNORECASE)
        for kw in [
            "không đường", "khong duong", "ít đường", "it duong", "có đường", "co duong",
            "zero calo", "zero", "light", "không calo", "vị chanh", "chanh", "dâu", "cam", "nho", "socola"
        ]:
            cleaned = re.sub(re.escape(kw), '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned

    @classmethod
    def _is_exact_same_product(cls, orig_name: str, candidate_name: str, brand: Optional[str] = None) -> bool:
        """
        Kiểm tra nghiêm ngặt: cùng thương hiệu, cùng hương vị/loại VÀ cùng dung tích
        (dùng để ghép đơn vị quy đổi Lẻ / Lốc / Thùng).
        """
        if not cls._is_same_product_line(orig_name, candidate_name, brand):
            return False

        o_low = orig_name.lower().replace("-", " ")
        c_low = candidate_name.lower().replace("-", " ")

        distinguishing_keywords = [
            "không đường", "khong duong", "ít đường", "it duong", "có đường", "co duong",
            "nguyên kem", "nguyen kem", "tách béo", "tach beo",
            "nguyên bản", "nguyen ban", "light", "zero", "plus", "calo",
            "crystal", "sleek", "soju",
            "hạnh nhân", "hanh nhan", "óc chó", "oc cho", "đậu đỏ", "dau do", "bắp", "bap",
            "dâu", "dau", "cam", "nho", "chanh", "socola", "lúa mạch", "lua mach",
            "yến mạch", "yen mach", "green farm", "dielac", "optimum", "a2", "hilo"
        ]
        for kw in distinguishing_keywords:
            if (kw in o_low) != (kw in c_low):
                return False

        vol_match = re.search(r'(\d+(?:[.,]\d+)?\s*(?:ml|l|lít|lit|g|kg))\b', o_low)
        c_vol_match = re.search(r'(\d+(?:[.,]\d+)?\s*(?:ml|l|lít|lit|g|kg))\b', c_low)
        if vol_match and c_vol_match:
            if vol_match.group(1).replace(" ", "") != c_vol_match.group(1).replace(" ", ""):
                return False
        elif vol_match or c_vol_match:
            # Một bên có dung tích, bên kia không có -> không chắc chắn cùng quy cách
            return False

        return True

    @classmethod
    def _is_same_product_line(cls, orig_name: str, candidate_name: str, brand: Optional[str] = None) -> bool:
        """
        Kiểm tra xem candidate_name có thuộc cùng thương hiệu / dòng sản phẩm với orig_name không
        (dùng để gợi ý các biến thể cùng dòng như Pepsi Thường vs Pepsi Zero, Dasani 510ml vs 1.5L).
        """
        o_low = orig_name.lower().replace("-", " ")
        c_low = candidate_name.lower().replace("-", " ")

        # 1. Đối chiếu Brand nếu có trong metadata
        if brand and str(brand).strip().lower() not in ["no", "none", ""]:
            b_low = str(brand).strip().lower().replace("-", " ")
            if b_low in o_low and b_low not in c_low:
                return False

        # 2. Đối chiếu các thương hiệu phổ biến trong tên sản phẩm
        for kb in cls.KNOWN_BRANDS:
            in_orig = kb in o_low
            in_cand = kb in c_low
            if in_orig != in_cand:
                return False

        # 3. Kiểm tra trùng lặp từ khóa đặc trưng (bỏ các từ danh mục chung như nước, tinh khiết, sữa...)
        generic_words = {
            "nước", "nuoc", "tinh", "khiết", "khiet", "khoáng", "khoang", "uống", "uong",
            "ngọt", "ngot", "có", "co", "ga", "giải", "giai", "khát", "khat",
            "sữa", "sua", "tươi", "tuoi", "tiệt", "tiet", "trùng", "trung",
            "bánh", "banh", "kẹo", "keo", "mì", "mi", "ăn", "an", "liền", "lien",
            "dầu", "dau", "gội", "goi", "tắm", "tam", "giặt", "giat", "xả", "xa",
            "bình", "binh", "chai", "lon", "hộp", "hop", "gói", "goi", "túi", "tui"
        }
        o_tokens = {
            t for t in re.findall(r'[a-zA-ZÀ-ỹ0-9]{2,}', cls._clean_broad_line_name(orig_name).lower())
            if not t.isdigit() and t not in generic_words
        }
        c_tokens = {
            t for t in re.findall(r'[a-zA-ZÀ-ỹ0-9]{2,}', cls._clean_broad_line_name(candidate_name).lower())
            if not t.isdigit() and t not in generic_words
        }
        if not o_tokens or not c_tokens:
            return False
        overlap = o_tokens & c_tokens
        return len(overlap) >= 1
