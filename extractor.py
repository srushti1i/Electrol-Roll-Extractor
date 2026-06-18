import io
import os
import pickle
import re
import unicodedata
import pandas as pd
from google.cloud import vision
from PIL import Image
import numpy as np
import fitz
import Levenshtein
from PIL import Image, ImageFile

# ------------------ PATHS ------------------
BASE_DIR = "/Users/srushtikiruvase/ElectionAnalysis"
INPUT_DIR = os.path.join(BASE_DIR, "Electoral Roll")
CACHE_DIR = os.path.join(BASE_DIR, "ElectionCache")
OUTPUT_DIR = os.path.join(BASE_DIR, "ElectionOutputs")
SUMMARY_EXCEL = os.path.join(OUTPUT_DIR, "Global_Electoral_Summary.xlsx")

os.makedirs(INPUT_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

# ------------------ CACHE HELPERS ------------------
def get_cache_paths(pdf_basename):
    pdf_cache_dir = os.path.join(CACHE_DIR, pdf_basename)
    os.makedirs(pdf_cache_dir, exist_ok=True)
    return (
        os.path.join(pdf_cache_dir, "ocr_cache.pkl"),
        os.path.join(pdf_cache_dir, "text_cache.pkl")
    )

def load_cache(file_path):
    try:
        if os.path.exists(file_path):
            with open(file_path, "rb") as f:
                return pickle.load(f)
        return {}
    except Exception as e:
        print(f"⚠️ Cache load error for {file_path}: {str(e)}")
        return {}

def save_cache(data, file_path):
    try:
        with open(file_path, "wb") as f:
            pickle.dump(data, f)
    except Exception as e:
        print(f"⚠️ Cache save error for {file_path}: {str(e)}")


# ------------------ HELPER: CHECK IF BOX IS DELETED ------------------
def is_deleted_box(ocr_text: str, box_image, client) -> bool:
    words = ocr_text.strip().split()
    cleaned_words = [unicodedata.normalize("NFKC", word.strip(".,:;")) for word in words]

    if "DELETED" in cleaned_words:
        print("✅ Found full 'DELETED' directly")
        return True
    if any("DELETED" in word for word in cleaned_words):
        print("🔍 Found 'DELETED' as a substring within a word")
        return True

    for word in cleaned_words:
        if len(word) >= 2 and word in "DELETED":
            print(f"🌀 Partial match '{word}' found in 'DELETED'")
            return True

    target = "DELETED"
    for word in cleaned_words:
        if len(word) < 4:
            continue
        for start in range(len(word) - 3):
            for end in range(start + 4, len(word) + 1):
                sub = word[start:end]
                if Levenshtein.distance(sub, target) <= 2:
                    print(f"🌀🌀 Found close match '{sub}' to 'DELETED'")
                    return True

    return False


# ------------------ COLUMN CONVERSION ------------------
def convert_page_to_single_column(input_path, output_path="single_column_output.png"):
    if os.path.exists(output_path):
        print(f"♻️ Single column image already exists: {output_path}")
        return

    img = Image.open(input_path)
    w, h = img.size

    img_np = np.array(img)
    top = int(0.03 * h)
    bottom = int(0.975 * h)
    left = int(0.02 * w)
    right = int(0.98 * w)
    cropped_img_np = img_np[top:bottom, left:right]
    cropped_img = Image.fromarray(cropped_img_np)

    cw, ch = cropped_img.size
    column_width = cw // 3

    col1 = cropped_img.crop((0, 0, column_width, ch))
    col2 = cropped_img.crop((column_width, 0, 2 * column_width, ch))
    col3 = cropped_img.crop((2 * column_width, 0, cw, ch))

    output_img = Image.new("RGB", (column_width, ch * 3))
    output_img.paste(col1, (0, 0))
    output_img.paste(col2, (0, ch))
    output_img.paste(col3, (0, ch * 2))

    output_img.save(output_path)
    print(f"✅ Converted and saved single column image as: {output_path}")

def load_and_resize_image(image_path, max_side=10000):
    img = Image.open(image_path)
    w, h = img.size
    if w > max_side or h > max_side:
        ratio = max_side / max(w, h)
        new_size = (int(w * ratio), int(h * ratio))
        img = img.resize(new_size, Image.LANCZOS)
        print(f"🔄 Resized image from {w}x{h} to {new_size}")
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format="PNG")
    return img_byte_arr.getvalue()


# ------------------ OCR EXTRACTION ------------------
def extract_text_with_positions(image_path, pdf_basename):
    ocr_cache_file, _ = get_cache_paths(pdf_basename)
    ocr_cache = load_cache(ocr_cache_file)

    if image_path in ocr_cache:
        print(f"✅ Using cached OCR for {os.path.basename(image_path)}")
        return ocr_cache[image_path]

    content = load_and_resize_image(image_path)
    client = vision.ImageAnnotatorClient()
    image = vision.Image(content=content)

    response = client.document_text_detection(image=image)
    if response.error.message:
        raise Exception(f"Google OCR Error: {response.error.message}")

    annotations = []
    for page in response.full_text_annotation.pages:
        for block in page.blocks:
            for paragraph in block.paragraphs:
                for word in paragraph.words:
                    word_text = ''.join([symbol.text for symbol in word.symbols])
                    vertices = [(v.x, v.y) for v in word.bounding_box.vertices]
                    annotations.append({
                        "text": word_text,
                        "vertices": vertices
                    })

    ocr_cache[image_path] = annotations
    save_cache(ocr_cache, ocr_cache_file)
    return annotations


# ------------------ GROUP WORDS INTO BOXES ------------------
def group_words_into_boxes(words, image_height, num_boxes=30):
    box_height = image_height / num_boxes
    grouped = {}
    for w in words:
        y_center = sum(v[1] for v in w["vertices"]) / 4
        box_idx = int(y_center // box_height)
        grouped.setdefault(box_idx, []).append(w["text"])
    return grouped


# ------------------ FIELD EXTRACTION HELPERS ------------------
def extract_name(text):
    pattern = re.compile(
        r'\bName\b\s*[:：\-]?\s*(.+?)\s*(?=\b(Husbands?|Fathers?|Mothers?|House Number|Age|Gender|Photo Available|Photo|[A-Z]{3}\d{7})\b|$)',
        re.IGNORECASE
    )
    match = pattern.search(text)
    if match:
        name = match.group(1).strip()
        name = name.replace('0.', 'O.').replace('0 ', 'O ')
        name = re.sub(r'\d+', '', name).strip()
        return name
    return None

def extract_voter_id(text):
    voter_id_match = re.search(
        r'(?:Voter ID|EPIC|Elector ID)\s*[:：]?\s*([A-Z]{2,4}\d{6,9})\b|'
        r'\b([A-Z]{2,4}\d{6,9})(?=\s|$)',
        text,
        re.IGNORECASE
    )
    if voter_id_match:
        return voter_id_match.group(1) or voter_id_match.group(2)
    return None


# ------------------ FULL BOX PARSER ------------------
def parse_voter_box_text(text):
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    text_full = ' '.join(lines)

    serial_match = re.search(r'^\s*(\d{1,4})\b', text_full)
    voter_id = extract_voter_id(text_full)
    name = extract_name(text_full)

    relation_type = None
    relation_name = None
    for line in lines:
        rel_match = re.search(r"\b(Father|Husband|Mother)['\u2019s]*\s*Name\s*[:：\-]?\s*([A-Z0-9O][a-zA-Z\s.\']+)", line, re.IGNORECASE)
        if rel_match:
            relation_type = rel_match.group(1).capitalize()
            relation_raw = rel_match.group(2).replace('0.', 'O.').replace('0 ', 'O ').strip()
            relation_name = re.split(r'\b(House Number|Age|Gender|Photo Available|Photo|[A-Z]{3}\d{7})\b', relation_raw)[0].strip()
            break

        others_match = re.search(r'\bOthers\s*[:：\-]?\s*([A-Z0-9O][a-zA-Z\s\.\']+)', line, re.IGNORECASE)
        if others_match:
            relation_type = "Others"
            relation_raw = others_match.group(1).replace('0.', 'O.').replace('0 ', 'O ').strip()
            relation_raw = re.split(r'\b(House Number|Age|Gender|Photo Available|Photo|[A-Z]{3}\d{7})\b', relation_raw)[0].strip()
            relation_name = re.sub(r'\d+', '', relation_raw).strip()
            break

    house = None
    for line in lines:
        if "House" in line:
            house_match = re.search(r'House\s*Number\s*[:：\-]?\s*(.+)', line, re.IGNORECASE)
            if house_match:
                house = house_match.group(1).strip()
                house = re.split(r'\b(?:Age|Gender|Photo Available|Photo|[A-Z]{3}\d{7})\b', house)[0].strip()
                break

    age = None
    gender = None
    for line in lines:
        age_match = re.search(r'Age\s*[:：#\-]?\s*(\d{1,3})', line, re.IGNORECASE)
        gender_match = re.search(r'(?:Gender|Gen|Ger)\s*[:：#\-+]?\s*(Male|Female)', line, re.IGNORECASE)
        if age_match:
            age = age_match.group(1)
        if gender_match:
            gender = gender_match.group(1).capitalize()
        if age or gender:
            break

    return {
        "Serial": serial_match.group(1) if serial_match else None,
        "Voter ID": voter_id,
        "Name": name,
        "Relation Type": relation_type,
        "Relation Name": relation_name,
        "House Number": house,
        "Age": age,
        "Gender": gender
    }


# -------------------- SUMMARY EXTRACTION --------------------
def convert_first_page_to_image(pdf_path, output_image_path):
    doc = fitz.open(pdf_path)
    page = doc.load_page(0)
    pix = page.get_pixmap(dpi=300)
    pix.save(output_image_path)
    doc.close()

def extract_text_from_image(image_path):
    client = vision.ImageAnnotatorClient()
    with io.open(image_path, 'rb') as image_file:
        content = image_file.read()
    image = vision.Image(content=content)
    response = client.document_text_detection(image=image)
    if response.error.message:
        raise Exception(f"❌ Google OCR Error: {response.error.message}")
    return response.full_text_annotation.text

def parse_vision_text(text):
    data = {}

    ac_match = re.search(r"Assembly Constituency\s*:\s*(\d+\s*-\s*[^\n]+)", text)
    if ac_match:
        data["Assembly Constituency"] = ac_match.group(1).strip()

    t = re.sub(r'\s+', ' ', text.strip())
    part_match = re.search(r"\bPart\s+(?:No\.?|Number)\s*[:\.\-]?\s*(\d{1,4})\b", t, re.IGNORECASE)
    if part_match:
        data["Part Number"] = part_match.group(1).strip()

    pc_match = re.search(r"Parliamentary Constituency.*?located\s*:\s*(\d+\s*-\s*[^\n]+)", text, re.DOTALL)
    if pc_match:
        data["Parliamentary Constituency"] = pc_match.group(1).strip()

    year_match = re.search(r"Year of Revision\s*[\n:]*\s*(\d{4})", text)
    if year_match:
        data["Year of Revision"] = year_match.group(1).strip()

    update_match = re.search(r"Date of Updation\s*[:\-]*\s*(\d{2}-\d{2}-\d{4})", text)
    if update_match:
        data["Date of Updation"] = update_match.group(1).strip()

    location_fields = {
        "Main Town or Village": r"Main Town or Village\s*:\s*(.+)",
        "Ward": r"Ward\s*:\s*(.+)",
        "Post Office": r"Post Office\s*:\s*(.+)",
        "Police Station": r"Police Station\s*:\s*(.+)",
        "Tehsil": r"Tehsil\s*:\s*(.+)",
        "District": r"District\s*:\s*(.+)",
        "Pin code": r"Pin code\s*:\s*(\d+)"
    }
    for key, pattern in location_fields.items():
        match = re.search(pattern, text)
        if match:
            data[key] = match.group(1).strip()

    polling_station_match = re.search(r"No\. and Name of Polling Station\s*:\s*(.+?)\n", text)
    if polling_station_match:
        data["Polling Station Name"] = polling_station_match.group(1).strip()

    address_match = re.search(r"Address of Polling Station\s*:\s*(.+)", text)
    if address_match:
        data["Polling Station Address"] = address_match.group(1).strip()

    aux_match = re.search(r"Number of Auxiliary Polling\s*Stations.*?:\s*(\d+)", text)
    if aux_match:
        data["Auxiliary Polling Stations"] = aux_match.group(1).strip()

    counts_match = re.search(
        r"Serial\s+No\.\s*Serial\s+No\.\s*Male\s+Female\s+Third\s+Gender\s+Total\s*\n(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)",
        text
    )
    if counts_match:
        data["Starting Serial No"] = counts_match.group(1)
        data["Ending Serial No"] = counts_match.group(2)
        data["Male Electors"] = counts_match.group(3)
        data["Female Electors"] = counts_match.group(4)
        data["Third Gender Electors"] = counts_match.group(5)
        data["Total Electors"] = counts_match.group(6)

    return data

def extract_summary_from_first_page(pdf_path):
    image_path = os.path.join(OUTPUT_DIR, "first_page_temp.png")
    convert_first_page_to_image(pdf_path, image_path)
    ocr_text = extract_text_from_image(image_path)
    parsed = parse_vision_text(ocr_text)

    print("\n📋 Parsed Data:\n" + "="*40)
    for k, v in parsed.items():
        print(f"{k}: {v}")

    return parsed


# ------------------ MAIN PER-PDF PROCESS ------------------
def process_pdf(pdf_path):
    base_name = os.path.splitext(os.path.basename(pdf_path))[0]
    output_dir = os.path.join(OUTPUT_DIR, f"cropped_pages/{base_name}")
    os.makedirs(output_dir, exist_ok=True)

    doc = fitz.open(pdf_path)
    start_page = 3
    end_page = len(doc) - 1
    all_parsed_data = []

    client = vision.ImageAnnotatorClient()
    ocr_cache_file, text_cache_file = get_cache_paths(base_name)
    ocr_cache = load_cache(ocr_cache_file)
    text_cache = load_cache(text_cache_file)
    ImageFile.LOAD_TRUNCATED_IMAGES = True

    for page_num in range(start_page - 1, end_page):
        page = doc.load_page(page_num)
        pix = page.get_pixmap(dpi=300)
        img_path = os.path.join(output_dir, f"page_{page_num + 1}.png")
        pix.save(img_path)

        try:
            with Image.open(img_path) as im:
                im.verify()
        except Exception as e:
            print(f"Corrupted image detected: {img_path}, error: {e}")

        single_column_img_path = os.path.join(output_dir, f"page_{page_num + 1}_single_column.png")
        convert_page_to_single_column(img_path, single_column_img_path)

        words = extract_text_with_positions(single_column_img_path, base_name)

        single_column_img = Image.open(single_column_img_path)
        img_height = single_column_img.height
        grouped_words = group_words_into_boxes(words, img_height, num_boxes=30)

        for idx in sorted(grouped_words.keys()):
            cache_key = f"{base_name}_page{page_num+1}_box{idx}"

            if cache_key in text_cache:
                ocr_text = text_cache[cache_key]
                print(f"✅ Loaded cached text for {cache_key}")
            else:
                ocr_text = " ".join(grouped_words[idx])
                text_cache[cache_key] = ocr_text

            if is_deleted_box(ocr_text, None, client):
                print(f"⛔ Skipped DELETED box: {cache_key}")
                continue

            if not ocr_text.strip():
                print(f"⚪ Skipped blank box: {cache_key}")
                continue

            parsed = parse_voter_box_text(ocr_text)
            all_parsed_data.append(parsed)

    save_cache(ocr_cache, ocr_cache_file)
    save_cache(text_cache, text_cache_file)
    doc.close()

    print("\n📋 Extracting summary from first page...")
    summary_data = extract_summary_from_first_page(pdf_path)
    part_number = summary_data.get("Part Number", "")

    for row in all_parsed_data:
        row["Part Number"] = part_number

    # Save/append to global summary Excel
    global_summary = [summary_data]
    if os.path.exists(SUMMARY_EXCEL):
        existing_df = pd.read_excel(SUMMARY_EXCEL)
        summary_df = pd.concat([existing_df, pd.DataFrame(global_summary)], ignore_index=True)
    else:
        summary_df = pd.DataFrame(global_summary)
    summary_df.to_excel(SUMMARY_EXCEL, index=False, engine="openpyxl")
    print(f"📊 Global summary updated: {SUMMARY_EXCEL}")

    # Save voter data per PDF
    df = pd.DataFrame(all_parsed_data)
    df = df.fillna("").astype(str)

    MAX_EXCEL_CELL_LENGTH = 32000
    def clean_cell(cell):
        try:
            cell = unicodedata.normalize("NFKC", cell)
            cell = re.sub(r"[\x00-\x1F\x7F]", "", cell)
            cell = cell.encode("utf-8", "ignore").decode("utf-8", "ignore")
            return cell[:MAX_EXCEL_CELL_LENGTH]
        except Exception:
            return ""

    for col in df.columns:
        df[col] = df[col].map(clean_cell)

    output_excel = os.path.join(OUTPUT_DIR, f"{base_name}_extracted.xlsx")
    df.to_excel(output_excel, index=False, engine="openpyxl")
    print(f"✅ Saved: {output_excel}")
    print(f"📊 Total records: {len(all_parsed_data)}")


# ------------------ RUN FOR ALL PDFs ------------------
if __name__ == "__main__":
    pdf_paths = [
        os.path.join(INPUT_DIR, f)
        for f in os.listdir(INPUT_DIR)
        if f.lower().endswith(".pdf")
    ]

    if not pdf_paths:
        print(f"No PDFs found in {INPUT_DIR}")
    else:
        print(f"Found {len(pdf_paths)} PDFs, starting extraction...")
        for pdf_path in pdf_paths:
            print(f"\n{'='*50}\nProcessing: {os.path.basename(pdf_path)}\n{'='*50}")
            process_pdf(pdf_path)