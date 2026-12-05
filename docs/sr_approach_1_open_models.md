# แนวทางที่ 1 — ต่อยอดด้วยโมเดล Open Source ที่มีอยู่แล้ว (ไม่ต้องเทรนเอง)

> เป้าหมาย: ทำให้ภาพ Sentinel-2 ใกล้เคียง Gamma Earth S2DR3 ให้มากที่สุดโดยใช้ของฟรี/โอเพนซอร์ส
> เริ่มจากสิ่งที่ S.BorderWatch มีอยู่แล้ว: `SEN2SR-Lite RGBN x4` (10 ม. → 2.5 ม.) + hard constraint FFT ใน `core/sr.py`

---

## 1. ทำความเข้าใจเป้าหมาย: Gamma Earth ทำอะไร

| หัวข้อ | Gamma Earth S2DR3 (ตามข้อมูลที่เผยแพร่) | BorderWatch ตอนนี้ |
|---|---|---|
| อินพุต | Sentinel-2 L1C/L2A ภาพเดียว | Sentinel-2 L2A (composite) |
| เอาต์พุต | ~1 ม./พิกเซล (x10), ทุกแบนด์ multispectral | 2.5 ม. (x4), 4 แบนด์ R,G,B,N |
| โมเดล | ปิด (proprietary) เทรนกับข้อมูลความละเอียดสูงจำนวนมาก | SEN2SR-Lite (CNN เล็ก) |
| ความรู้สึกตอนดู | คม ขอบอาคาร/ถนนชัด | นุ่ม ขอบเบลอ |

ความต่างหลัก ๆ มีสามข้อ: **(1) อัตราขยาย x10 กับ x4, (2) โมเดลใหญ่และเทรนด้วยข้อมูลที่ดีกว่า, (3) มีส่วน generative (GAN/diffusion) ทำให้ดูคม**

> ⚠️ ความคมที่ x10 ส่วนใหญ่เป็นรายละเอียดที่โมเดล "เดา" ขึ้นมา Sentinel-2 เก็บข้อมูลจริงได้ราว 10 ม. ภาพ SR จึงใช้ดูด้วยตาเท่านั้น
> ห้ามใช้นับวัตถุที่เล็กกว่า ~5–10 ม. หรือใช้เป็นหลักฐาน (ตรงกับคำเตือนที่มีอยู่แล้วใน `core/sr.py`)

---

## 2. แนวคิด: ต่อหลายขั้น (Cascade) + ใช้หลายวัน (Multi-temporal)

```
S2 L2A หลายวัน (ปลอดเมฆ)
   │
   ├─(ก) Multi-image fusion ──► ภาพ 10 ม. ที่สะอาดขึ้น (ลด noise, ได้ sub-pixel shift)
   │
   ├─(ข) Stage 1: SEN2SR (รุ่นเต็ม ไม่ใช่ Lite) x4 ──► 2.5 ม.  [ยึดความถูกต้องทาง spectral]
   │
   ├─(ค) Stage 2: Generative x2–x4 (ESRGAN / Diffusion) ──► 1.25 – 0.6 ม.  [เพิ่มความคม]
   │
   └─(ง) Consistency check: downsample กลับเป็น 10 ม. แล้วเทียบกับภาพจริง ──► ตัด/ลดส่วนที่ AI เดาเกิน
```

### (ก) Multi-image / Multi-temporal fusion
- Sentinel-2 ผ่านซ้ำทุก ~5 วัน แต่ละรอบตำแหน่งพิกเซลเลื่อนกันเล็กน้อย (sub-pixel) การรวมหลายภาพจึงได้ **ข้อมูลจริงเพิ่ม** ไม่ใช่แค่ AI เดา
- โมเดลอ้างอิง:
  - **Satlas Super-Resolution** (Allen AI, `allenai/satlas-super-resolution`) — ESRGAN รับ S2 ได้หลายภาพพร้อมกัน เทรนให้ออกมาเหมือนภาพ NAIP
    ข้อควรระวัง: ข้อมูลเทรนเป็นของสหรัฐฯ บ้าน/ถนนในไทยอาจถูกวาดให้ "ดูเป็นอเมริกา"
  - **HighRes-net / WorldStrat baseline** — multi-frame SR ที่เทรนกับ SPOT 1.5 ม. ทั่วโลก (ตรวจ license ของ dataset ก่อนใช้งานจริง)
- ทำได้ทันทีโดยไม่ต้องใช้ AI: ตอนนี้ `core/stac.py` ทำ composite (median/blend) อยู่แล้ว ปรับให้เก็บภาพดี 4–8 วันแยกกันไว้ก่อน แล้วส่งเป็น stack เข้าโมเดล MISR

### (ข) Stage 1 — อัปเกรด SEN2SR-Lite → SEN2SR รุ่นเต็ม
- แพ็กเกจ `sen2sr` / Hugging Face `tacofoundation/sen2sr` มีหลายรุ่น (Lite = CNN เล็ก, รุ่นเต็ม = backbone ใหญ่กว่า)
- มีโหมด **Reference** สำหรับแบนด์ 20 ม. (Red-edge, SWIR) → ขยายเป็น 2.5 ม. ได้ ทำให้ได้ multispectral ครบแบบ S2DR3
- ใช้ `tools/export_onnx.py` แบบเดิมได้ (เปลี่ยน URL/คลาสโมเดล) และเก็บ hard constraint FFT ไว้เหมือนเดิม
- คาดว่าจะช้ากว่า Lite ประมาณ 3–10 เท่า ต้องทดสอบบน DirectML ว่า op ทุกตัวรองรับ (โดยเฉพาะ Mamba/attention)

### (ค) Stage 2 — Generative upscaler (ส่วนที่ทำให้ภาพ "คมแบบ Gamma")
| ตัวเลือก | ลักษณะ | ข้อดี | ข้อเสีย |
|---|---|---|---|
| **LDSR-S2** (ESA OpenSR, `opensr-model`) | Latent diffusion สำหรับ S2 โดยตรง | ออกแบบมาสำหรับ S2, มี **uncertainty map** บอกว่าตรงไหน AI เดา | ช้ามาก (หลาย step), ONNX/DirectML ทำยาก |
| **Real-ESRGAN / HAT-GAN** | GAN สำหรับภาพทั่วไป | เร็ว, export ONNX ง่าย, คม | ไม่รู้จักภาพดาวเทียม เกิด texture แปลก ๆ ต้องปรับจูน |
| **SwinIR / HAT (non-GAN)** | Transformer แบบ PSNR-oriented | ไม่ค่อย hallucinate | ไม่คมเท่า GAN |
| **DiffusionSat** | Diffusion foundation model สำหรับดาวเทียม | รองรับ metadata (วัน, พิกัด) | ใหญ่มาก เหมาะกับการวิจัย |

คำแนะนำ: ใช้ **Real-ESRGAN x2 (RGB)** เป็นตัวต้นแบบก่อน เพราะเร็วและ export ONNX ได้แน่นอน
ส่วน **LDSR-S2** ใช้เป็นโหมด "คุณภาพสูง / ช้า" แบบ opt-in ที่ส่ง uncertainty map ออกมาด้วย

### (ง) Consistency check (สำคัญมากสำหรับงานความมั่นคง)
- ใช้หลักการเดียวกับ hard constraint ที่มีอยู่: `downsample(SR) ≈ LR` ถ้าเพี้ยนเกินเกณฑ์ให้ลดน้ำหนัก stage 2 ในบริเวณนั้น
- ใช้ **`opensr-test`** (ESA) วัดค่า consistency / synthesis / hallucination ของแต่ละโมเดลบน AOI ของเราเอง

---

## 3. การเชื่อมเข้ากับ BorderWatch

| จุด | การเปลี่ยนแปลง |
|---|---|
| `core/stac.py` | เพิ่มโหมดคืนค่าเป็น stack หลายวัน (นอกเหนือจาก composite) |
| `core/sr.py` | แยก pipeline เป็น `stage1()` → `stage2()` → `consistency()` ให้ `SCALE` ตั้งค่าได้ (4 / 8) |
| `models/` | `sen2sr_full_*.onnx`, `realesrgan_x2_rgb.onnx` (ขนาดไฟล์และเวลา build เพิ่มขึ้น) |
| UI (`web/app.js`) | ตัวเลือก "ความละเอียด AI: 2.5 ม. / 1.25 ม. (ทดลอง)" + toggle แสดง uncertainty |
| หน่วยความจำ | x8 = พิกเซลเพิ่ม 64 เท่าจาก 10 ม. ต้องจำกัดขนาด AOI หรือเขียน COG ทีละ tile (มีอยู่แล้ว) |

---

## 4. ประเมินแนวทาง

| เกณฑ์ | คะแนน |
|---|---|
| ความยาก | ⭐⭐ ปานกลาง (ส่วนใหญ่เป็นงาน integrate/export ONNX) |
| เวลา | 1–3 สัปดาห์สำหรับต้นแบบ |
| ต้นทุน | ฟรี (GPU ที่มีอยู่) |
| ความใกล้เคียง Gamma | ~60–75% ด้านความรู้สึกตอนดู ความคมที่ 1 ม. ยังสู้ไม่ได้ |
| ความเสี่ยง | โมเดลที่เทรนจากต่างประเทศทำให้ texture ไม่เข้ากับภูมิประเทศไทย และต้องตรวจ license ของ checkpoint ทุกตัว |

### ขั้นตอนทดลองที่แนะนำ (POC)
1. เลือก AOI ทดสอบ 3 แบบ: ชุมชน/อาคาร, ป่า-แม่น้ำชายแดน, ถนน/ด่าน
2. รัน baseline: bicubic, SEN2SR-Lite (ปัจจุบัน), SEN2SR full, +Real-ESRGAN x2, LDSR-S2
3. เทียบกับภาพอ้างอิงความละเอียดสูง (เช่น ภาพโดรนของโครงการเอง) ด้วย LPIPS + consistency + ให้คนดู
4. วัดเวลาประมวลผลต่อ 10×10 กม. บน DirectML
5. เลือก combination ที่คุ้มที่สุดแล้วค่อย integrate

### อ้างอิงเพื่อค้นต่อ
- SEN2SR — `github.com/ESAOpenSR/sen2sr`, HF `tacofoundation/sen2sr`
- LDSR-S2 — `github.com/ESAOpenSR/opensr-model`
- opensr-test — `github.com/ESAOpenSR/opensr-test`
- Satlas Super-Resolution — `github.com/allenai/satlas-super-resolution`
- WorldStrat — `github.com/worldstrat/worldstrat`
- Real-ESRGAN — `github.com/xinntao/Real-ESRGAN`; HAT — `github.com/XPixelGroup/HAT`
- DiffusionSat — `github.com/samar-khanna/DiffusionSat`

*(ชื่อ repo/รุ่นโมเดลอาจเปลี่ยนไปแล้ว ตรวจสอบเวอร์ชันล่าสุดและ license ก่อนใช้งาน)*
