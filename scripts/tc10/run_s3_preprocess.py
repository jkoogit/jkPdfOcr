# -*- coding: utf-8 -*-
"""
TC10-S3: OpenCV 전처리 + Tesseract 30면 (전처리 효과 측정)
================================================================
- S3a: 그레이스케일 + CLAHE (조명 정규화) → tesseract
- S3b: S3a + 적응 이진화 (Sauvola류 Gaussian adaptive) → tesseract
- 원근 보정: 페이지 외곽 컨투어 검출 시만 적용 (실패 시 원본 유지 — 원본 보존 원칙)
- 메트릭: E1 토큰완전일치 recall (coverage.py와 동일)
"""
import sys
import os
import json
import time
import subprocess

sys.stdout.reconfigure(encoding='utf-8')

import cv2
import numpy as np

IMG_DIR = r'D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr'
OUT_DIR = r'D:\dev\resource\pdf-ocr\res_ocr_tesseract'
TESSERACT = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
TESSDATA = r'C:\Program Files\Tesseract-OCR\tessdata'
PAGES = list(range(1, 31))

S3A_DIR = os.path.join(OUT_DIR, 'TC10-S3a')  # CLAHE grayscale
S3B_DIR = os.path.join(OUT_DIR, 'TC10-S3b')  # CLAHE + binarize
os.makedirs(S3A_DIR, exist_ok=True)
os.makedirs(S3B_DIR, exist_ok=True)


def perspective_correct(img):
    """페이지 외곽 4각형 컨투어 검출 시 원근 보정. 실패 시 원본 반환."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape
    # 엣지 → 컨투어
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edge = cv2.Canny(blur, 50, 150)
    edge = cv2.dilate(edge, np.ones((3, 3), np.uint8), iterations=2)
    contours, _ = cv2.findContours(edge, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return img, False
    # 가장 큰 컨투어
    c = max(contours, key=cv2.contourArea)
    area_ratio = cv2.contourArea(c) / (h * w)
    if area_ratio < 0.3:  # 페이지가 화면의 30% 미만이면 실패로 간주
        return img, False
    peri = cv2.arcLength(c, True)
    approx = cv2.approxPolyDP(c, 0.02 * peri, True)
    if len(approx) == 4:
        pts = approx.reshape(4, 2).astype('float32')
        # 순서 정렬: TL, TR, BR, BL
        s = pts.sum(axis=1)
        d = np.diff(pts, axis=1).ravel()
        ordered = np.array([
            pts[np.argmin(s)],   # TL
            pts[np.argmin(d)],   # TR
            pts[np.argmax(s)],   # BR
            pts[np.argmax(d)],   # BL
        ], dtype='float32')
        (tl, tr, br, bl) = ordered
        widthA = np.linalg.norm(br - bl)
        widthB = np.linalg.norm(tr - tl)
        maxWidth = int(max(widthA, widthB))
        heightA = np.linalg.norm(tr - br)
        heightB = np.linalg.norm(tl - bl)
        maxHeight = int(max(heightA, heightB))
        if maxWidth < 100 or maxHeight < 100:
            return img, False
        dst = np.array([
            [0, 0], [maxWidth - 1, 0],
            [maxWidth - 1, maxHeight - 1], [0, maxHeight - 1]
        ], dtype='float32')
        M = cv2.getPerspectiveTransform(ordered, dst)
        warped = cv2.warpPerspective(img, M, (maxWidth, maxHeight))
        return warped, True
    return img, False


def preprocess(img_bgr):
    """공통 전처리: 원근보정(조건부) → 그레이스케일 → CLAHE"""
    corrected, was_corrected = perspective_correct(img_bgr)
    gray = cv2.cvtColor(corrected, cv2.COLOR_BGR2GRAY) if corrected.ndim == 3 else corrected
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    return enhanced, was_corrected


def binarize(enhanced):
    """적응 이진화 (Gaussian, block 31, C 10)"""
    return cv2.adaptiveThreshold(enhanced, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY, 31, 10)


def run_tesseract(img_path, out_base):
    t0 = time.time()
    proc = subprocess.run(
        [TESSERACT, img_path, out_base, '-l', 'kor+eng', '--tessdata-dir', TESSDATA],
        capture_output=True, text=True, timeout=300
    )
    return time.time() - t0, proc.returncode


def imread_unicode(path):
    """OpenCV imread는 Windows ANSI 코드페이지로 경로 처리 → 한글 경로 실패.
    numpy tofile/fromfile 우회: Python이 유니스트로 읽고 바이트로 디코드."""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return img


def main():
    results_a, results_b = [], []
    corrected_count = 0

    for i in PAGES:
        img_path = os.path.join(IMG_DIR, f'그냥pg_{i:03d}.jpg')
        if not os.path.exists(img_path):
            continue
        img = imread_unicode(img_path)
        if img is None:
            print(f'p{i:02d}: READ FAIL')
            continue

        # 전처리
        enhanced, was_corrected = preprocess(img)
        if was_corrected:
            corrected_count += 1
        binary = binarize(enhanced)

        # S3a: CLAHE grayscale
        a_path = os.path.join(S3A_DIR, f'pg_{i:03d}_pre.png')
        cv2.imwrite(a_path, enhanced)
        sec_a, rc_a = run_tesseract(a_path, os.path.join(S3A_DIR, f'pg_{i:03d}'))

        # S3b: CLAHE + binarize
        b_path = os.path.join(S3B_DIR, f'pg_{i:03d}_pre.png')
        cv2.imwrite(b_path, binary)
        sec_b, rc_b = run_tesseract(b_path, os.path.join(S3B_DIR, f'pg_{i:03d}'))

        results_a.append({'page': i, 'seconds': round(sec_a, 1), 'exit': rc_a})
        results_b.append({'page': i, 'seconds': round(sec_b, 1), 'exit': rc_b})
        print(f'p{i:02d}: S3a {sec_a:.1f}s / S3b {sec_b:.1f}s' + (' [원근보정 적용]' if was_corrected else ''), flush=True)

    # 정리: 전처리 중간 PNG는 텍스트 측정 후 삭제 (용량 절약)
    for d in [S3A_DIR, S3B_DIR]:
        for f in os.listdir(d):
            if f.endswith('_pre.png'):
                os.remove(os.path.join(d, f))

    total_a = sum(r['seconds'] for r in results_a)
    total_b = sum(r['seconds'] for r in results_b)
    summary = {
        'test': 'TC10-S3',
        'variants': {
            'S3a': {'desc': '그레이스케일+CLAHE', 'pages': len(results_a),
                    'total_seconds': round(total_a, 1),
                    'avg_seconds_per_page': round(total_a / max(len(results_a), 1), 1),
                    'per_page': results_a},
            'S3b': {'desc': '그레이스케일+CLAHE+적응이진화', 'pages': len(results_b),
                    'total_seconds': round(total_b, 1),
                    'avg_seconds_per_page': round(total_b / max(len(results_b), 1), 1),
                    'per_page': results_b},
        },
        'perspective_corrected_pages': corrected_count,
    }
    with open(os.path.join(OUT_DIR, 'TC10-S3_timing.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    print()
    print(f'=== TC10-S3 완료: 원근보정 적용 {corrected_count}/30면 ===')
    print(f'S3a 평균 {summary["variants"]["S3a"]["avg_seconds_per_page"]}s/면')
    print(f'S3b 평균 {summary["variants"]["S3b"]["avg_seconds_per_page"]}s/면')


if __name__ == '__main__':
    main()
