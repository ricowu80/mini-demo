# app.py
from fastapi import FastAPI, File, UploadFile, HTTPException
from paddleocr import PaddleOCR
import cv2
import numpy as np
import logging
import os
import tempfile
from pathlib import Path
from io import BytesIO 
# 文档处理
import docx
import pdfplumber
from pdf2image import convert_from_bytes

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Document OCR Service")

# 初始化 OCR 引擎（仅支持 lang 和 use_angle_cls）
ocr_engine = PaddleOCR(use_angle_cls=True, lang='ch')

def extract_text_from_docx(file_bytes: bytes) -> str:
    """从 .docx 提取文本"""
    from io import BytesIO
    doc = docx.Document(BytesIO(file_bytes))
    return "\n".join([para.text for para in doc.paragraphs])

def extract_text_from_pdf_with_ocr(pdf_bytes: bytes) -> str:
    """对 PDF 每一页做 OCR"""
    logger.info("Performing OCR on PDF pages...")
    try:
        # 将 PDF 转为图像列表（每页一张图）
        images = convert_from_bytes(pdf_bytes, dpi=200)  # DPI 越高越准，但越慢
        all_text = []
        for i, image in enumerate(images):
            logger.info(f"OCR page {i+1}/{len(images)}")
            # 转为 OpenCV 格式
            img = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)
            result = ocr_engine.ocr(img, cls=True)
            if result and result[0]:
                page_text = "\n".join([line[1][0] for line in result[0]])
                all_text.append(page_text)
        return "\n\n--- Page Break ---\n\n".join(all_text)
    except Exception as e:
        logger.error(f"OCR failed on PDF: {e}")
        raise HTTPException(status_code=500, detail=f"OCR error: {str(e)}")

def try_extract_pdf_text(pdf_bytes: bytes) -> str:
    """先尝试直接提取文本，失败则用 OCR"""
    try:
        # 方法1: 用 pdfplumber 尝试提取
        with pdfplumber.open(BytesIO(pdf_bytes)) as pdf:
            text = ""
            for page in pdf.pages:
                text += (page.extract_text() or "") + "\n"
            if text.strip():
                logger.info("Extracted text from PDF directly.")
                return text
    except Exception as e:
        logger.warning(f"Direct PDF text extraction failed: {e}")

    # 方法2: fallback 到 OCR
    return extract_text_from_pdf_with_ocr(pdf_bytes)

@app.post("/extract-text")
async def extract_text(file: UploadFile = File(...)):
    logger.info(f"Received file: {file.filename}, content-type: {file.content_type}")
    
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename missing")

    suffix = Path(file.filename).suffix.lower()
    contents = await file.read()

    try:
        if suffix == ".docx":
            text = extract_text_from_docx(contents)
        elif suffix == ".pdf":
            text = try_extract_pdf_text(contents)
        else:
            raise HTTPException(status_code=400, detail="Unsupported file type. Only .pdf and .docx allowed.")
        
        return {"filename": file.filename, "text": text}
    
    except Exception as e:
        logger.error(f"Processing failed: {e}")
        raise HTTPException(status_code=500, detail=f"Processing error: {str(e)}")
