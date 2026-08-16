"""种子数据生成器 —— 3C 电子元器件

设计要点：
1. **幂等**：以业务主键（supplierCode / partCode / orderNumber）upsert，
   重复运行 `python seed.py` 不产生重复数据。
2. **按族构造**：每个物料族 = 1 个源料号（EOL/NRND）+ 若干合格候选 + 2 个诱饵。
   合格候选与源料号参数完全一致（仅编码/厂商不同），诱饵只破坏一个维度。
   **这样三件套的自洽性由构造保证，而不是靠手写碰运气。**
3. **真实料号**：编码取自各原厂公开型号，参数按 datasheet 量级设定。
4. 诱饵覆盖全部校验维度：封装/标称值/耐压/介质/温度/引脚/生命周期。
"""
from __future__ import annotations

import json
import random
import sqlite3
from datetime import datetime, timedelta

from app.db import get_conn, init_db

random.seed(20261214)   # 固定种子，保证每次生成的数据完全一致
NOW = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

TEMP_IND = "-55~125℃"    # 工业级
TEMP_COM = "0~70℃"       # 商业级


# ============================================================
# 供应商：原厂 / 授权代理 / 独立分销商 三层
# ============================================================
SUPPLIERS = [
    ("SUP-A-001", "深圳华强电子（授权代理）", "authorized",
     ["Murata", "TDK", "Yageo"], "A", "月结60天", 14, 5000),
    ("SUP-A-002", "世平兴业电子（授权代理）", "authorized",
     ["TI", "ST", "NXP"], "A", "月结45天", 21, 10000),
    ("SUP-A-003", "中电港电子（授权代理）", "authorized",
     ["Murata", "Samsung", "AOS"], "A", "月结60天", 18, 8000),
    ("SUP-A-004", "科通芯城（授权代理）", "authorized",
     ["ST", "Infineon", "Microchip"], "B", "月结30天", 25, 5000),
    ("SUP-A-005", "深圳芯智汇电子（授权代理）", "authorized",
     ["JST", "Molex", "TE"], "A", "月结60天", 12, 3000),
    ("SUP-A-006", "北高智科技（授权代理）", "authorized",
     ["TI", "ADI", "Maxim"], "B", "月结45天", 20, 6000),
    ("SUP-A-007", "力源信息（授权代理）", "authorized",
     ["Murata", "Yageo", "Nippon"], "A", "月结60天", 15, 4000),
    ("SUP-A-008", "大联大商贸（授权代理）", "authorized",
     ["Samsung", "Micron", "Winbond"], "A", "月结90天", 28, 20000),
    ("SUP-I-001", "深圳市福田区芯城电子", "independent",
     [], "B", "现款现货", 3, 100),
    ("SUP-I-002", "深圳市宝安区恒信元器件", "independent",
     [], "C", "现款现货", 2, 50),
    ("SUP-I-003", "东莞市长安镇捷达电子", "independent",
     [], "B", "预付30%", 5, 200),
    ("SUP-I-004", "深圳市南山区华芯微电子", "independent",
     [], "C", "现款现货", 4, 100),
    ("SUP-I-005", "广州市天河区利达电子", "independent",
     [], "D", "现款现货", 7, 300),
    ("SUP-I-006", "苏州市工业园区信达电子", "independent",
     [], "B", "预付50%", 6, 500),
    ("SUP-I-007", "深圳市龙华区永盛电子", "independent",
     [], "C", "现款现货", 3, 100),
    ("SUP-O-001", "村田（中国）投资有限公司", "original",
     ["Murata"], "A", "月结90天", 35, 50000),
    ("SUP-O-002", "意法半导体（中国）投资有限公司", "original",
     ["ST"], "A", "月结90天", 42, 100000),
    ("SUP-O-003", "德州仪器（上海）有限公司", "original",
     ["TI"], "A", "月结90天", 45, 80000),
    ("SUP-O-004", "国巨电子（中国）有限公司", "original",
     ["Yageo"], "A", "月结60天", 30, 30000),
    ("SUP-O-005", "安森美半导体（中国）有限公司", "original",
     ["ON", "AOS"], "A", "月结90天", 40, 60000),
]


def seed_suppliers(conn: sqlite3.Connection) -> dict[str, int]:
    ids: dict[str, int] = {}
    for code, name, tier, brands, rating, terms, lead, moq in SUPPLIERS:
        conn.execute(
            """INSERT INTO suppliers
               (supplierCode,name,tier,authorizedBrands,authCertExpiry,contactPerson,
                phone,email,address,creditRating,paymentTerms,leadTimeDays,
                minOrderAmount,status,deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,0,?,?)
               ON CONFLICT(supplierCode) DO UPDATE SET
                 name=excluded.name, tier=excluded.tier,
                 authorizedBrands=excluded.authorizedBrands,
                 creditRating=excluded.creditRating,
                 paymentTerms=excluded.paymentTerms,
                 leadTimeDays=excluded.leadTimeDays,
                 minOrderAmount=excluded.minOrderAmount,
                 updateTime=excluded.updateTime""",
            (
                code, name, tier, json.dumps(brands, ensure_ascii=False),
                "2027-06-30" if tier != "independent" else None,
                "张经理", "1380000" + str(random.randint(1000, 9999)),
                f"{code.lower()}@example.com",
                "深圳市南山区科技园", rating, terms, lead, moq, NOW, NOW,
            ),
        )
        ids[code] = conn.execute(
            "SELECT id FROM suppliers WHERE supplierCode=?", (code,)
        ).fetchone()["id"]
    return ids


# ============================================================
# 物料族定义
# ============================================================
# 族格式：
#   sub     二级分类
#   pkg     封装
#   spec    完整结构化参数（替代料校验的全部依据）
#   name    物料名
#   src     (编码, 厂商, 单价, 生命周期)
#   goods   [(编码, 厂商, 单价), ...]  —— 与 src 参数完全一致
#   decoys  [(编码, 厂商, 单价, patch, 维度), ...]  —— patch 只破坏一个维度
#
# patch 支持的键：
#   普通键        → 覆盖 spec 中同名字段
#   "package"     → 覆盖封装
#   "_lifecycle"  → 覆盖生命周期

def F(sub, pkg, spec, name, src, goods, decoys) -> dict:
    return dict(sub=sub, pkg=pkg, spec=spec, name=name,
                src=src, goods=goods, decoys=decoys)


def mlcc(cap, volt, diel, pkg, temp=TEMP_IND) -> dict:
    return {"capacitance": cap, "ratedVoltage": volt, "dielectric": diel,
            "tolerance": "±10%", "tempRange": temp, "pins": 2}


def resistor(res, power, pkg, temp=TEMP_IND) -> dict:
    return {"resistance": res, "powerRating": power, "tolerance": "±1%",
            "tempRange": temp, "pins": 2}


def inductor(ind, cur, pkg, temp=TEMP_IND) -> dict:
    return {"inductance": ind, "ratedCurrent": cur, "tolerance": "±20%",
            "tempRange": temp, "pins": 2}


def bead(imp, cur, pkg, temp=TEMP_IND) -> dict:
    return {"impedance": imp, "ratedCurrent": cur, "tolerance": "±25%",
            "tempRange": temp, "pins": 2}


def tantalum(cap, volt, pkg, temp=TEMP_IND) -> dict:
    return {"capacitance": cap, "ratedVoltage": volt, "polarity": "有极性",
            "tolerance": "±10%", "tempRange": temp, "pins": 2}


def mosfet(channel, vds, cur, pkg, pins=3, temp=TEMP_IND) -> dict:
    return {"channel": channel, "vds": vds, "id": cur,
            "tempRange": temp, "pins": pins}


def generic(pins, temp=TEMP_IND, **kw) -> dict:
    d = {"pins": pins, "tempRange": temp}
    d.update(kw)
    return d


FAMILIES: list[dict] = [
    # ============ MLCC（8 族）============
    F("MLCC", "0603", mlcc("100nF", "16V", "X7R", "0603"),
      "多层陶瓷电容 100nF 16V X7R 0603",
      ("GRM188R71C104KA01D", "Murata", 0.012, "EOL"),
      [("GRM188R71C104KA01J", "Murata", 0.014),
       ("CL10B104KO8NNNC", "Samsung", 0.010),
       ("C1608X7R1C104K080AC", "TDK", 0.012)],
      [("GRM21BR71C104KA01L", "Murata", 0.020, {"package": "0805"}, "package"),
       ("GRM188R71C105KA12D", "Murata", 0.045, {"capacitance": "1uF"}, "value")]),

    F("MLCC", "0603", mlcc("100nF", "50V", "X7R", "0603"),
      "多层陶瓷电容 100nF 50V X7R 0603",
      ("GRM188R71H104KA93D", "Murata", 0.018, "量产"),
      [("CC0603KRX7R9BB104", "Yageo", 0.013),
       ("CL10B104KB8NNNC", "Samsung", 0.011),
       ("C1608X7R1H104K080AC", "TDK", 0.016)],
      [("GRM188R71C104KA01D", "Murata", 0.012, {"ratedVoltage": "16V"}, "voltage"),
       ("GRM188R71H104KA93D_X", "Murata", 0.019, {"_lifecycle": "EOL"}, "lifecycle")]),

    F("MLCC", "0603", mlcc("1uF", "16V", "X7R", "0603"),
      "多层陶瓷电容 1uF 16V X7R 0603",
      ("GRM188R71C105KA12D", "Murata", 0.045, "NRND"),
      [("CL10B105KO8NNNC", "Samsung", 0.042),
       ("C1608X7R1C105K080AC", "TDK", 0.048),
       ("CC0603KRX7R7BB105", "Yageo", 0.040)],
      [("GRM188R71C104KA01D", "Murata", 0.012, {"capacitance": "100nF"}, "value"),
       ("GRM21BR71C105KA01L", "Murata", 0.060, {"package": "0805"}, "package")]),

    F("MLCC", "0805", mlcc("4.7uF", "16V", "X7R", "0805"),
      "多层陶瓷电容 4.7uF 16V X7R 0805",
      ("GRM21BR71C475KA01L", "Murata", 0.080, "量产"),
      [("CL21B475KO8NNNC", "Samsung", 0.075),
       ("C2012X7R1C475K125AC", "TDK", 0.085),
       ("CC0805KRX7R7BB475", "Yageo", 0.070)],
      [("GRM21BR71A106KA73L", "Murata", 0.150, {"capacitance": "10uF"}, "value"),
       ("GRM188R71C475KA01D", "Murata", 0.070, {"package": "0603"}, "package")]),

    F("MLCC", "0805", mlcc("10uF", "10V", "X7R", "0805"),
      "多层陶瓷电容 10uF 10V X7R 0805",
      ("GRM21BR71A106KA73L", "Murata", 0.150, "量产"),
      [("CL21A106KOQNNNC", "Samsung", 0.140),
       ("C2012X7R1A106K125AC", "TDK", 0.160),
       ("CC0805KRX7R6BB106", "Yageo", 0.135)],
      # 注意：10uF 25V 是合法替代（耐压更高），不能当诱饵。
      # 正确的诱饵是"耐压更低"或"容值不同"。
      [("GRM21BR71C475KA01L", "Murata", 0.080, {"capacitance": "4.7uF"}, "value"),
       ("GRM21BR71A106KA73L_L", "Murata", 0.155,
        {"ratedVoltage": "6.3V"}, "voltage")]),

    F("MLCC", "0603", mlcc("100pF", "50V", "C0G", "0603"),
      "多层陶瓷电容 100pF 50V C0G 0603",
      ("GRM1885C1H101JA01D", "Murata", 0.015, "量产"),
      [("CC0603JRNPO9BN101", "Yageo", 0.016),
       ("C1608C0G1H101J080AA", "TDK", 0.017),
       ("CL10C101JB8NNNC", "Samsung", 0.014)],
      [("GRM188R71C104KA01D", "Murata", 0.012,
        {"capacitance": "100nF", "dielectric": "X7R"}, "value"),
       ("GRM1885C1H470JA01D", "Murata", 0.013, {"capacitance": "47pF"}, "value")]),

    F("MLCC", "1206", mlcc("2.2uF", "50V", "X7R", "1206"),
      "多层陶瓷电容 2.2uF 50V X7R 1206",
      ("GRM31CR71H225KA88L", "Murata", 0.220, "量产"),
      [("CL31B225KBHNNNE", "Samsung", 0.210),
       ("C3216X7R1H225K160AC", "TDK", 0.230),
       ("CC1206KRX7R9BB225", "Yageo", 0.200)],
      [("GRM31CR61E226KE15L", "Murata", 0.420, {"capacitance": "22uF"}, "value"),
       ("GRM21BR71H225KA88L", "Murata", 0.190, {"package": "0805"}, "package")]),

    F("MLCC", "0805", mlcc("10uF", "25V", "X7R", "0805"),
      "多层陶瓷电容 10uF 25V X7R 0805",
      ("GRM21BR61E106KA73L", "Murata", 0.180, "量产"),
      [("CL21B106KAYNNNE", "Samsung", 0.175),
       ("C2012X7R1E106K125AC", "TDK", 0.185),
       ("CC0805KKX7R8BB106", "Yageo", 0.170)],
      [("GRM21BR71A106KA73L", "Murata", 0.150, {"ratedVoltage": "10V"}, "voltage"),
       ("GRM31CR61E226KE15L", "Murata", 0.420, {"package": "1206"}, "package")]),

    # ============ 片式电阻（8 族）============
    F("片式电阻", "0603", resistor("10kΩ", "0.1W", "0603"),
      "贴片电阻 10kΩ 0.1W 0603",
      ("RC0603FR-0710KL", "Yageo", 0.003, "EOL"),
      [("CRCW060310K0FKEA", "Vishay", 0.004),
       ("AC0603FR-0710KL", "Yageo", 0.004),
       ("RK73H1JTTD1002F", "KOA", 0.005)],
      [("RC0805FR-0710KL", "Yageo", 0.005, {"package": "0805"}, "package"),
       ("RC0603FR-07100RL", "Yageo", 0.003, {"resistance": "100Ω"}, "value")]),

    F("片式电阻", "0603", resistor("100Ω", "0.1W", "0603"),
      "贴片电阻 100Ω 0.1W 0603",
      ("RC0603FR-07100RL", "Yageo", 0.003, "量产"),
      [("CRCW0603100RFKEA", "Vishay", 0.004),
       ("AC0603FR-07100RL", "Yageo", 0.004),
       ("RK73H1JTTD1000F", "KOA", 0.005)],
      [("RC0603FR-071KL", "Yageo", 0.003, {"resistance": "1kΩ"}, "value"),
       ("RC0402FR-07100RL", "Yageo", 0.002, {"package": "0402"}, "package")]),

    F("片式电阻", "0603", resistor("1kΩ", "0.1W", "0603"),
      "贴片电阻 1kΩ 0.1W 0603",
      ("RC0603FR-071KL", "Yageo", 0.003, "量产"),
      [("CRCW06031K00FKEA", "Vishay", 0.004),
       ("AC0603FR-071KL", "Yageo", 0.004),
       ("RK73H1JTTD1001F", "KOA", 0.005)],
      [("RC0603FR-0710KL", "Yageo", 0.003, {"resistance": "10kΩ"}, "value"),
       ("RC0603FR-074K7L", "Yageo", 0.003, {"resistance": "4.7kΩ"}, "value")]),

    F("片式电阻", "0603", resistor("4.7kΩ", "0.1W", "0603"),
      "贴片电阻 4.7kΩ 0.1W 0603",
      ("RC0603FR-074K7L", "Yageo", 0.003, "量产"),
      [("CRCW06034K70FKEA", "Vishay", 0.004),
       ("AC0603FR-074K7L", "Yageo", 0.004),
       ("RK73H1JTTD4701F", "KOA", 0.005)],
      [("RC0603FR-071KL", "Yageo", 0.003, {"resistance": "1kΩ"}, "value"),
       ("RC0805FR-074K7L", "Yageo", 0.005, {"package": "0805"}, "package")]),

    F("片式电阻", "0603", resistor("10Ω", "0.1W", "0603"),
      "贴片电阻 10Ω 0.1W 0603",
      ("RC0603FR-0710RL", "Yageo", 0.003, "量产"),
      [("CRCW060310R0FKEA", "Vishay", 0.004),
       ("AC0603FR-0710RL", "Yageo", 0.004),
       ("RK73H1JTTD10R0F", "KOA", 0.005)],
      [("RC0603FR-07100RL", "Yageo", 0.003, {"resistance": "100Ω"}, "value"),
       ("RC0402FR-0710RL", "Yageo", 0.002, {"package": "0402"}, "package")]),

    F("片式电阻", "0805", resistor("10kΩ", "0.125W", "0805"),
      "贴片电阻 10kΩ 0.125W 0805",
      ("RC0805FR-0710KL", "Yageo", 0.005, "量产"),
      [("CRCW080510K0FKEA", "Vishay", 0.006),
       ("AC0805FR-0710KL", "Yageo", 0.006),
       ("RK73H2ATTD1002F", "KOA", 0.007)],
      [("RC0603FR-0710KL", "Yageo", 0.003, {"package": "0603"}, "package"),
       ("RC0805FR-07100RL", "Yageo", 0.005, {"resistance": "100Ω"}, "value")]),

    F("片式电阻", "0805", resistor("100Ω", "0.125W", "0805"),
      "贴片电阻 100Ω 0.125W 0805",
      ("RC0805FR-07100RL", "Yageo", 0.005, "量产"),
      [("CRCW0805100RFKEA", "Vishay", 0.006),
       ("AC0805FR-07100RL", "Yageo", 0.006),
       ("RK73H2ATTD1000F", "KOA", 0.007)],
      [("RC0805FR-0710KL", "Yageo", 0.005, {"resistance": "10kΩ"}, "value"),
       ("RC1206FR-07100RL", "Yageo", 0.008, {"package": "1206"}, "package")]),

    F("片式电阻", "1206", resistor("10kΩ", "0.25W", "1206"),
      "贴片电阻 10kΩ 0.25W 1206",
      ("RC1206FR-0710KL", "Yageo", 0.008, "量产"),
      [("CRCW120610K0FKEA", "Vishay", 0.009),
       ("AC1206FR-0710KL", "Yageo", 0.009),
       ("RK73H2BTTD1002F", "KOA", 0.010)],
      [("RC0805FR-0710KL", "Yageo", 0.005, {"package": "0805"}, "package"),
       ("RC1206FR-071KL", "Yageo", 0.008, {"resistance": "1kΩ"}, "value")]),

    # ============ 功率电感（3 族）============
    F("功率电感", "1210", inductor("10uH", "0.5A", "1210"),
      "功率电感 10uH 0.5A 1210",
      ("LQH32CN100K23L", "Murata", 0.180, "EOL"),
      [("NLCV32T-100K-PF", "TDK", 0.170),
       ("CLF6045T-100M", "TDK", 0.190),
       ("VLS252010ET-100M", "TDK", 0.165)],
      [("LQH44PN100MPRL", "Murata", 0.320, {"package": "1812"}, "package"),
       ("LQH32CN4R7M23L", "Murata", 0.190, {"inductance": "4.7uH"}, "value")]),

    F("功率电感", "1210", inductor("4.7uH", "0.8A", "1210"),
      "功率电感 4.7uH 0.8A 1210",
      ("LQH32CN4R7M23L", "Murata", 0.190, "量产"),
      [("NLCV32T-4R7M-PF", "TDK", 0.180),
       ("VLS252010ET-4R7M", "TDK", 0.175),
       ("CLF6045T-4R7M", "TDK", 0.200)],
      [("LQH32CN100K23L", "Murata", 0.180, {"inductance": "10uH"}, "value"),
       ("LQH44PN4R7MPRL", "Murata", 0.330, {"package": "1812"}, "package")]),

    F("功率电感", "1812", inductor("10uH", "1.2A", "1812"),
      "功率电感 10uH 1.2A 1812",
      ("LQH44PN100MPRL", "Murata", 0.320, "量产"),
      [("SRN4018-100M", "Bourns", 0.150),
       ("CDRH104R-100MC", "Sumida", 0.420),
       ("VLS4012ET-100M", "TDK", 0.300)],
      [("LQH32CN100K23L", "Murata", 0.180, {"package": "1210"}, "package"),
       ("LQH44PN4R7MPRL", "Murata", 0.330, {"inductance": "4.7uH"}, "value")]),

    # ============ 磁珠（3 族）============
    F("磁珠", "0603", bead("120Ω", "2.0A", "0603"),
      "贴片磁珠 120Ω 2.0A 0603",
      ("BLM18PG121SN1D", "Murata", 0.020, "EOL"),
      [("MPZ1608S121ATAH0", "TDK", 0.018),
       ("BLM18PG121SH1D", "Murata", 0.021),
       ("HZ0603B121R-10", "Laird", 0.022)],
      [("BLM18PG221SN1D", "Murata", 0.022, {"impedance": "220Ω"}, "value"),
       ("BLM21PG121SN1D", "Murata", 0.035, {"package": "0805"}, "package")]),

    F("磁珠", "0603", bead("220Ω", "1.5A", "0603"),
      "贴片磁珠 220Ω 1.5A 0603",
      ("BLM18PG221SN1D", "Murata", 0.022, "量产"),
      [("MPZ1608S221ATAH0", "TDK", 0.020),
       ("BLM18PG221SH1D", "Murata", 0.023),
       ("HZ0603B221R-10", "Laird", 0.024)],
      [("BLM18PG121SN1D", "Murata", 0.020, {"impedance": "120Ω"}, "value"),
       ("BLM21PG221SN1D", "Murata", 0.038, {"package": "0805"}, "package")]),

    F("磁珠", "0805", bead("330Ω", "2.0A", "0805"),
      "贴片磁珠 330Ω 2.0A 0805",
      ("BLM21PG331SN1D", "Murata", 0.035, "量产"),
      [("MPZ2012S331ATAH0", "TDK", 0.032),
       ("BLM21PG331SH1D", "Murata", 0.036),
       ("HZ0805B331R-10", "Laird", 0.038)],
      [("BLM21PG221SN1D", "Murata", 0.038, {"impedance": "220Ω"}, "value"),
       ("BLM18PG331SN1D", "Murata", 0.022, {"package": "0603"}, "package")]),

    # ============ 钽电容（3 族）============
    F("钽电容", "3528", tantalum("100uF", "10V", "3528"),
      "钽电容 100uF 10V 3528",
      ("TPSB107K010R0400", "KEMET", 0.850, "EOL"),
      [("TAJD107K010RNJ", "AVX", 0.880),
       ("TPSB107K010R0500", "KEMET", 0.820),
       ("593D107X9010D2TE3", "Vishay", 0.900)],
      [("TPSB476K016R0250", "KEMET", 0.720, {"capacitance": "47uF"}, "value"),
       ("TPSB107K010R0400_N", "KEMET", 0.860,
        {"polarity": "无极性"}, "polarity")]),

    F("钽电容", "3528", tantalum("47uF", "16V", "3528"),
      "钽电容 47uF 16V 3528",
      ("TPSB476K016R0250", "KEMET", 0.720, "量产"),
      [("TAJD476K016RNJ", "AVX", 0.750),
       ("TPSB476K016R0400", "KEMET", 0.700),
       ("593D476X9016D2TE3", "Vishay", 0.780)],
      [("TPSB107K010R0400", "KEMET", 0.850, {"capacitance": "100uF"}, "value"),
       ("TAJB226K020RNJ", "AVX", 0.450, {"capacitance": "22uF"}, "value")]),

    F("钽电容", "3216", tantalum("10uF", "16V", "3216"),
      "钽电容 10uF 16V 3216",
      ("TAJA106K016RNJ", "AVX", 0.280, "量产"),
      [("TPSA106K016R1800", "KEMET", 0.270),
       ("593D106X9016A2TE3", "Vishay", 0.300),
       ("TAJA106K016SNJ", "AVX", 0.285)],
      [("TAJB226K020RNJ", "AVX", 0.450, {"capacitance": "22uF"}, "value"),
       ("TAJA106K016RNJ_P", "AVX", 0.290,
        {"polarity": "无极性"}, "polarity")]),

    # ============ MOSFET（3 族）============
    # 注意：BSS138 是 50V/0.2A 的真实规格，只能出现在对应族，不能同时做 30V 族的源
    F("MOSFET", "SOT-23", mosfet("N沟道", "30V", "5.7A", "SOT-23"),
      "MOSFET N沟道 30V 5.7A SOT-23",
      ("AO3400A", "AOS", 0.120, "EOL"),
      [("SI2302CDS", "Vishay", 0.100),
       ("AO3400", "AOS", 0.125),
       ("AOD3400", "AOS", 0.130)],
      [("AO3401A", "AOS", 0.130, {"channel": "P沟道"}, "channel"),
       ("AO3400A_V", "AOS", 0.122, {"vds": "20V"}, "vds")]),

    F("MOSFET", "SOT-23", mosfet("P沟道", "30V", "4.0A", "SOT-23"),
      "MOSFET P沟道 30V 4.0A SOT-23",
      ("AO3401A", "AOS", 0.130, "量产"),
      [("SI2301CDS", "Vishay", 0.110),
       ("AO3401", "AOS", 0.135),
       ("DMP3098L", "Diodes", 0.115)],
      [("AO3400A", "AOS", 0.120, {"channel": "N沟道"}, "channel"),
       ("AO3401A_L", "AOS", 0.140, {"id": "2.0A"}, "id")]),

    F("MOSFET", "SOT-23", mosfet("N沟道", "50V", "0.2A", "SOT-23"),
      "MOSFET N沟道 50V 0.2A SOT-23",
      ("BSS138", "ON", 0.080, "量产"),
      [("BSS138W", "ON", 0.085),
       ("2N7002", "ON", 0.075),
       ("BSS138LT1G", "ON", 0.082)],
      [("SI2302CDS", "Vishay", 0.100, {"vds": "20V"}, "vds"),
       ("BSS138_N", "ON", 0.088, {"_lifecycle": "EOL"}, "lifecycle")]),

    # ============ MCU（2 族）============
    F("MCU", "LQFP-48", generic(48, TEMP_IND, cores=1, flash="64KB"),
      "MCU ARM Cortex-M3 72MHz 64KB LQFP-48",
      ("STM32F103C8T6", "ST", 8.50, "量产"),
      [("STM32F103C8T6TR", "ST", 8.60),
       ("GD32F103C8T6", "GigaDevice", 6.80),
       ("APM32F103C8T6", "ApexMic", 7.20)],
      [("STM32F030C8T6", "ST", 5.20, {"cores": 1, "flash": "64KB"}, "temp"),
       ("STM32F103C8T6_L", "ST", 8.70, {"pins": 64}, "pins")]),

    F("MCU", "LQFP-48", generic(48, TEMP_COM, cores=1, flash="64KB"),
      "MCU ARM Cortex-M0 48MHz 64KB LQFP-48",
      ("STM32F030C8T6", "ST", 5.20, "量产"),
      [("STM32F030C8T6TR", "ST", 5.30),
       ("GD32F030C8T6", "GigaDevice", 4.10),
       ("APM32F030C8T6", "ApexMic", 4.50)],
      # 注意：工业级(-55~125)对商业级(0~70)是覆盖关系，属合法替代，不能当诱饵。
      # 制造"温度不覆盖"必须让候选范围【更窄】于源料号。
      # 源料号是 0~70℃，故候选需为如 -20~60℃ 这种两头都不覆盖的区间。
      [("STM32F030C8T6_T", "ST", 5.25, {"tempRange": "-20~60℃"}, "temp"),
       ("STM32F030C8T6_L", "ST", 5.40, {"package": "LQFP-64"}, "package")]),

    # ============ LDO（2 族）============
    F("LDO", "SOT-223", generic(3, TEMP_IND, outputVoltage="3.3V", outputCurrent="1A"),
      "LDO 稳压器 3.3V 1A SOT-223",
      ("AMS1117-3.3", "AMS", 0.180, "量产"),
      [("LM1117-3.3", "TI", 0.220),
       ("AMS1117-3.3V", "AMS", 0.185),
       ("LM3940-3.3", "TI", 0.230)],
      [("LM1117-5.0", "TI", 0.220, {"outputVoltage": "5.0V"}, "value"),
       ("AMS1117-3.3_S", "AMS", 0.190, {"package": "SOT-89"}, "package")]),

    F("LDO", "SOT-23-5", generic(5, TEMP_IND, outputVoltage="3.3V", outputCurrent="300mA"),
      "LDO 稳压器 3.3V 300mA SOT-23-5",
      ("TLV70233PDBVR", "TI", 0.150, "量产"),
      [("TLV70233QDBVRQ1", "TI", 0.160),
       ("LP2985-3.3", "TI", 0.140),
       ("AP2112K-3.3", "Diodes", 0.130)],
      [("TLV70233PDBVR_V", "TI", 0.155, {"outputVoltage": "1.8V"}, "value"),
       ("TLV70233PDBVR_P", "TI", 0.158, {"pins": 6}, "pins")]),

    # ============ 连接器（3 族）============
    F("连接器", "THT-4", generic(4, TEMP_IND, pitch="2.54mm"),
      "连接器 2.54mm 4Pin 直插",
      ("XH2.54-4P", "JST", 0.080, "量产"),
      [("XH2.54-4P-JST", "JST", 0.085),
       ("PH2.0-4P", "JST", 0.070),
       ("A2541-4P", "Molex", 0.075)],
      [("XH2.54-2P", "JST", 0.050, {"pins": 2}, "pins"),
       ("53398-0471", "Molex", 0.420, {"package": "SMD-4"}, "package")]),

    F("连接器", "THT-2", generic(2, TEMP_IND, pitch="2.54mm"),
      "连接器 2.54mm 2Pin 直插",
      ("XH2.54-2P", "JST", 0.050, "量产"),
      [("XH2.54-2P-JST", "JST", 0.055),
       ("PH2.0-2P", "JST", 0.045),
       ("A2541-2P", "Molex", 0.048)],
      [("XH2.54-4P", "JST", 0.080, {"pins": 4}, "pins"),
       ("XH2.54-2P_S", "JST", 0.052, {"package": "SMD-2"}, "package")]),

    F("连接器", "SMD-4", generic(4, TEMP_IND, pitch="1.25mm"),
      "连接器 1.25mm 4Pin 卧贴",
      ("53398-0471", "Molex", 0.420, "量产"),
      [("53398-0471-M", "Molex", 0.430),
       ("XH1.25-4P", "JST", 0.400),
       ("A1251-4P", "Molex", 0.410)],
      [("XH2.54-4P", "JST", 0.080, {"package": "THT-4"}, "package"),
       ("53398-0471_P", "Molex", 0.440, {"pins": 6}, "pins")]),

    # ============ 晶振（2 族）============
    F("晶振", "HC-49S", generic(2, TEMP_IND, frequency="8MHz"),
      "晶振 8.000MHz 直插 HC-49S",
      ("HC-49S-8.000MHz", "NDK", 0.350, "EOL"),
      [("HC-49S-8.000M", "NDK", 0.360),
       ("HC-49US-8.000MHz", "Kyocera", 0.340),
       ("X49SM-8.000MHz", "Yangxing", 0.320)],
      [("HC-49S-16.000MHz", "NDK", 0.360, {"frequency": "16MHz"}, "value"),
       ("X32258MSB4SI", "NDK", 0.480, {"package": "3225"}, "package")]),

    F("晶振", "HC-49S", generic(2, TEMP_IND, frequency="16MHz"),
      "晶振 16.000MHz 直插 HC-49S",
      ("HC-49S-16.000MHz", "NDK", 0.360, "EOL"),
      [("HC-49S-16.000M", "NDK", 0.370),
       ("HC-49US-16.000MHz", "Kyocera", 0.350),
       ("X49SM-16.000MHz", "Yangxing", 0.330)],
      [("HC-49S-8.000MHz", "NDK", 0.350, {"frequency": "8MHz"}, "value"),
       ("HC-49S-16.000MHz_S", "NDK", 0.375, {"package": "HC-49U"}, "package")]),

    # ============ TVS（2 族）============
    F("TVS", "SMA", generic(2, TEMP_IND, polarity="单向", standoffVoltage="5V"),
      "TVS 二极管 5V 单向 SMA",
      ("SMAJ5.0A", "Littelfuse", 0.130, "NRND"),
      [("SMAJ5.0A-LF", "Littelfuse", 0.135),
       ("P4SMA5.0A", "Vishay", 0.125),
       ("SMAJ5.0CA", "ON", 0.140)],
      # 注意：12V 对 5V 是耐压更高，属合法替代，不能当诱饵。
      # 正确诱饵：耐压更低、封装不同、极性不同。
      [("SMAJ3.3A", "Littelfuse", 0.128, {"standoffVoltage": "3.3V"}, "standoff_voltage"),
       ("SMBJ5.0A", "Littelfuse", 0.260, {"package": "SMB"}, "package")]),

    F("TVS", "SMB", generic(2, TEMP_IND, polarity="双向", standoffVoltage="15V"),
      "TVS 二极管 15V 双向 SMB",
      ("SMBJ15CA", "Littelfuse", 0.260, "量产"),
      [("SMBJ15CA-LF", "Littelfuse", 0.265),
       ("P6SMB15CA", "Vishay", 0.250),
       ("SMBJ15CA-E3", "Vishay", 0.255)],
      [("SMAJ12A", "Littelfuse", 0.140, {"package": "SMA"}, "package"),
       ("SMBJ5.0A", "Littelfuse", 0.260,
        {"polarity": "单向", "standoffVoltage": "5V"}, "polarity")]),

    # ============ LED（2 族）============
    F("LED", "0603", generic(2, TEMP_IND, color="红光"),
      "贴片 LED 0603 红光",
      ("LTST-C191KRKT", "Lite-On", 0.030, "量产"),
      [("LTST-C191KRKT-L", "Lite-On", 0.032),
       ("19-217/R6C-AL1M2VY/3T", "Everlight", 0.028),
       ("KT-0603R", "Kingbright", 0.029)],
      [("LTST-C191KGKT", "Lite-On", 0.032, {"color": "绿光"}, "color"),
       ("LTST-C171KRKT", "Lite-On", 0.031, {"package": "0805"}, "package")]),

    F("LED", "0603", generic(2, TEMP_IND, color="绿光"),
      "贴片 LED 0603 绿光",
      ("LTST-C191KGKT", "Lite-On", 0.032, "量产"),
      [("LTST-C191KGKT-L", "Lite-On", 0.034),
       ("19-217/G7C-AL1M2VY/3T", "Everlight", 0.030),
       ("KT-0603G", "Kingbright", 0.031)],
      [("LTST-C191KRKT", "Lite-On", 0.030, {"color": "红光"}, "color"),
       ("LTST-C171KGKT", "Lite-On", 0.033, {"package": "0805"}, "package")]),

    # ============ PCB（1 族）============
    F("PCB", "100x100", generic(0, TEMP_IND, layers=4, surface="沉金"),
      "印制电路板 4层 FR4 沉金 1.6mm 100x100",
      ("PCB-4L-100x100-FR4", "嘉立创", 12.00, "量产"),
      [("PCB-4L-100x100-FR4-A", "嘉立创", 12.50),
       ("PCB-4L-100x100-ENIG", "深南电路", 11.80),
       ("PCB-4L-100x100-FR4-B", "景旺电子", 12.20)],
      [("PCB-2L-50x50-FR4", "嘉立创", 3.50, {"package": "50x50"}, "package"),
       ("PCB-4L-100x100-FR4_C", "嘉立创", 12.30, {"pins": 1}, "pins")]),
]


# ============================================================
# 构建物料 + 三件套
# ============================================================
CATEGORY_OF = {
    "MLCC": "被动元件", "片式电阻": "被动元件", "功率电感": "被动元件",
    "磁珠": "被动元件", "钽电容": "被动元件", "铝电解": "被动元件",
    "MOSFET": "分立半导体", "TVS": "分立半导体",
    "MCU": "集成电路", "LDO": "集成电路",
    "连接器": "连接器", "PCB": "PCB",
    "晶振": "晶振与时钟", "LED": "光电器件",
}

MFR_OF_CODE = {}


def build_parts() -> tuple[list[dict], list[tuple[str, str, list[str]]]]:
    """返回 (全部物料, 三件套列表)

    两阶段构建，解决编码冲突：
      阶段一：先建全部【源料号 + 合格候选】，它们都是真实料号，必须全局唯一。
      阶段二：再建【诱饵】。诱饵分两种：
        · 若编码已在阶段一出现（说明它本身就是库里另一个真实料号），
          直接复用该料号作为诱饵 —— 这才是真实业务场景：
          "候选是库里另一颗料，但参数不匹配"。
        · 若编码是新的（专为测试构造），则以 `-D{n}` 保证唯一。

    这样三件套引用的都是库里真实存在的物料，校验器能跑出真实结果。
    """
    parts: list[dict] = []
    by_code: dict[str, dict] = {}

    def add(code, mfr, price, pkg, spec, name, lifecycle, sub, cat):
        if code in by_code:
            raise ValueError(f"真实料号重复: {code}")
        rec = {
            "partCode": code,
            "name": name,
            "subCategory": sub,
            "category": cat,
            "manufacturer": mfr,
            "package": pkg,
            "spec": dict(spec),
            "purchasePrice": price,
            "lifecycle": lifecycle,
        }
        parts.append(rec)
        by_code[code] = rec
        return rec

    # ---------- 阶段一：源料号 + 合格候选 ----------
    for fam in FAMILIES:
        sub = fam["sub"]
        cat = CATEGORY_OF.get(sub, "其他")
        src_code, src_mfr, src_price, src_life = fam["src"]
        add(src_code, src_mfr, src_price, fam["pkg"], fam["spec"],
            fam["name"], src_life, sub, cat)

        for code, mfr, price in fam["goods"]:
            add(code, mfr, price, fam["pkg"], fam["spec"],
                fam["name"], "量产", sub, cat)

    # ---------- 阶段二：诱饵 ----------
    triplets: list[tuple[str, str, list[str]]] = []
    for fam in FAMILIES:
        sub = fam["sub"]
        cat = CATEGORY_OF.get(sub, "其他")
        src_code = fam["src"][0]
        good_code = fam["goods"][0][0]

        decoy_codes: list[str] = []
        for code, mfr, price, patch, _dim in fam["decoys"]:
            if code in by_code:
                # 已在库中：直接复用真实料号作为诱饵
                decoy_codes.append(code)
                continue

            spec2 = dict(fam["spec"])
            pkg2 = fam["pkg"]
            life2 = "量产"
            for k, v in patch.items():
                if k == "package":
                    pkg2 = v
                elif k == "_lifecycle":
                    life2 = v
                else:
                    spec2[k] = v
            rec = add(code, mfr, price, pkg2, spec2, fam["name"],
                      life2, sub, cat)
            decoy_codes.append(rec["partCode"])

        triplets.append((src_code, good_code, decoy_codes[:2]))

    return parts, triplets


def seed_parts(conn: sqlite3.Connection, sup_ids: dict[str, int]) -> dict[str, int]:
    parts, _ = build_parts()

    authorized = ["SUP-A-001", "SUP-A-002", "SUP-A-003", "SUP-A-004",
                  "SUP-A-005", "SUP-A-006", "SUP-A-007", "SUP-A-008"]
    independent = ["SUP-I-001", "SUP-I-002", "SUP-I-003", "SUP-I-004",
                   "SUP-I-005", "SUP-I-006", "SUP-I-007"]

    ids: dict[str, int] = {}
    for i, p in enumerate(parts):
        sup_code = (independent[i % len(independent)]
                    if i % 9 == 8
                    else authorized[i % len(authorized)])

        conn.execute(
            """INSERT INTO parts
               (partCode,name,category,subCategory,manufacturer,model,specification,
                package,spec,unit,purchasePrice,suggestedRetailPrice,stockWarningValue,
                supplierId,lifecycle,leadTimeDays,moq,rohs,description,
                deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,0,?,?)
               ON CONFLICT(partCode) DO UPDATE SET
                 name=excluded.name, category=excluded.category,
                 subCategory=excluded.subCategory,
                 manufacturer=excluded.manufacturer,
                 package=excluded.package, spec=excluded.spec,
                 purchasePrice=excluded.purchasePrice,
                 supplierId=excluded.supplierId,
                 lifecycle=excluded.lifecycle,
                 updateTime=excluded.updateTime""",
            (
                p["partCode"], p["name"], p["category"], p["subCategory"],
                p["manufacturer"], p["partCode"], p["name"],
                p["package"], json.dumps(p["spec"], ensure_ascii=False), "个",
                p["purchasePrice"],
                round(p["purchasePrice"] * 1.25, 4),
                random.choice([100, 200, 500, 1000, 2000, 5000]),
                sup_ids[sup_code], p["lifecycle"],
                random.choice([7, 14, 21, 30, 45]),
                random.choice([100, 500, 1000, 4000]),
                f'{p["manufacturer"]} {p["name"]}',
                NOW, NOW,
            ),
        )
        ids[p["partCode"]] = conn.execute(
            "SELECT id FROM parts WHERE partCode=?", (p["partCode"],)
        ).fetchone()["id"]

    return ids


def seed_inventory(conn: sqlite3.Connection, part_ids: dict[str, int]) -> None:
    """库存：所有三件套源料号都低于安全库存（保证缺料场景可触发）。"""
    _parts, triplets = build_parts()
    src_codes = {t[0] for t in triplets}

    for i, (code, pid) in enumerate(part_ids.items()):
        safety = random.choice([500, 1000, 2000, 5000])

        if code in src_codes:
            current = random.randint(0, max(1, safety // 4))     # 明显缺料
        elif i % 5 == 0:
            current = random.randint(0, max(1, safety // 2))     # 另 20% 也低
        else:
            current = safety + random.randint(100, safety * 3)

        conn.execute(
            """INSERT INTO inventory
               (partId,currentQuantity,reservedQty,inTransitQty,safetyStock,
                warehouseLocation,updateTime)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(partId) DO UPDATE SET
                 currentQuantity=excluded.currentQuantity,
                 reservedQty=excluded.reservedQty,
                 inTransitQty=excluded.inTransitQty,
                 safetyStock=excluded.safetyStock,
                 warehouseLocation=excluded.warehouseLocation,
                 updateTime=excluded.updateTime""",
            (
                pid, current, random.randint(0, 100), random.randint(0, 500),
                safety,
                random.choice(["A区-01", "A区-02", "B区-01", "B区-02", "C区-01"]),
                NOW,
            ),
        )


def seed_orders(conn: sqlite3.Connection, part_ids: dict[str, int]) -> None:
    codes = list(part_ids.keys())
    base = datetime.now() - timedelta(days=365)

    for i in range(60):
        order_no = f"PO2026{i + 1:04d}"
        order_time = (base + timedelta(days=i * 6)).strftime("%Y-%m-%d %H:%M:%S")
        status = i % 5

        chosen = random.sample(codes, random.randint(1, 4))
        details = []
        total = 0.0
        for c in chosen:
            qty = random.choice([100, 500, 1000, 2000, 5000])
            row = conn.execute(
                "SELECT purchasePrice FROM parts WHERE partCode=?", (c,)
            ).fetchone()
            base_price = row["purchasePrice"] if row else 1.0
            unit_price = round(base_price * random.uniform(0.85, 1.15), 4)
            total += qty * unit_price
            details.append({
                "partId": part_ids[c], "quantity": qty, "unitPrice": unit_price,
                "isAlternative": 1 if random.random() < 0.15 else 0,
            })

        conn.execute(
            """INSERT INTO orders
               (orderNumber,totalAmount,status,remark,orderTime,deleted,createTime,updateTime)
               VALUES (?,?,?,?,?,0,?,?)
               ON CONFLICT(orderNumber) DO UPDATE SET
                 totalAmount=excluded.totalAmount, status=excluded.status,
                 orderTime=excluded.orderTime, updateTime=excluded.updateTime""",
            (order_no, round(total, 2), status, "种子数据", order_time, NOW, NOW),
        )
        oid = conn.execute(
            "SELECT id FROM orders WHERE orderNumber=?", (order_no,)
        ).fetchone()["id"]

        conn.execute("DELETE FROM order_details WHERE orderId=?", (oid,))
        for d in details:
            conn.execute(
                """INSERT INTO order_details
                   (orderId,partId,quantity,unitPrice,isAlternative,remark)
                   VALUES (?,?,?,?,?,?)""",
                (oid, d["partId"], d["quantity"], d["unitPrice"],
                 d["isAlternative"], None),
            )


def main() -> None:
    print("初始化数据库…")
    init_db()

    parts, triplets = build_parts()
    print(f"  物料族构造完成: {len(parts)} 条物料 / {len(triplets)} 组三件套")

    conn = get_conn()
    try:
        conn.execute("BEGIN")

        # ---- 清理测试残留 ----
        # 契约测试（test_api_contract.py）每次运行都会创建带时间戳的
        # SUP-TEST-* / TEST-PART-* / PO-CONTRACT-* 数据，用于验证写接口。
        # 这些不是种子数据，每次 seed 前必须清掉，否则会污染统计口径
        # （例如供应商 tier 出现 NULL、物料分类统计失真）。
        test_sups = [
            r["id"] for r in conn.execute(
                "SELECT id FROM suppliers WHERE supplierCode LIKE 'SUP-TEST-%'"
            ).fetchall()
        ]
        test_parts = [
            r["id"] for r in conn.execute(
                "SELECT id FROM parts WHERE partCode LIKE 'TEST-PART-%'"
            ).fetchall()
        ]
        test_orders = [
            r["id"] for r in conn.execute(
                "SELECT id FROM orders WHERE orderNumber LIKE 'PO-CONTRACT-%' "
                "OR orderNumber LIKE 'PO-P0-%'"
            ).fetchall()
        ]
        if test_sups or test_parts or test_orders:
            print(f"  清理测试残留: 供应商 {len(test_sups)} / "
                  f"物料 {len(test_parts)} / 订单 {len(test_orders)}")
            for pid in test_parts:
                conn.execute("DELETE FROM order_details WHERE partId=?", (pid,))
                conn.execute("DELETE FROM inventory WHERE partId=?", (pid,))
                conn.execute("DELETE FROM parts WHERE id=?", (pid,))
            for oid in test_orders:
                conn.execute("DELETE FROM order_details WHERE orderId=?", (oid,))
                conn.execute("DELETE FROM orders WHERE id=?", (oid,))
            for sid in test_sups:
                conn.execute("UPDATE parts SET supplierId=NULL WHERE supplierId=?", (sid,))
                conn.execute("DELETE FROM suppliers WHERE id=?", (sid,))

        # 审批令牌是一次性的，测试产生的历史记录没有保留价值
        conn.execute("DELETE FROM approvals")

        # ---- 清理不在本次构建集合中的旧数据 ----
        # 这是"幂等"的另一半：upsert 保证不重复，清理保证不留残留。
        # 若只做 upsert，历史版本生成过、新版本已删除的料号会永远留在库里。
        keep = {p["partCode"] for p in parts}
        old = {
            r["partCode"]
            for r in conn.execute("SELECT partCode FROM parts").fetchall()
        }
        stale = old - keep
        if stale:
            print(f"  清理旧物料 {len(stale)} 条…")
            for code in stale:
                pid_row = conn.execute(
                    "SELECT id FROM parts WHERE partCode=?", (code,)
                ).fetchone()
                if pid_row:
                    pid = pid_row["id"]
                    conn.execute("DELETE FROM order_details WHERE partId=?", (pid,))
                    conn.execute("DELETE FROM inventory WHERE partId=?", (pid,))
                    conn.execute("DELETE FROM parts WHERE id=?", (pid,))

        print("  供应商…")
        sup_ids = seed_suppliers(conn)
        print(f"    {len(sup_ids)} 条")

        print("  物料…")
        part_ids = seed_parts(conn, sup_ids)
        print(f"    {len(part_ids)} 条")

        print("  库存…")
        seed_inventory(conn, part_ids)
        print(f"    {len(part_ids)} 条")

        print("  订单…")
        seed_orders(conn, part_ids)
        n_orders = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
        n_details = conn.execute("SELECT COUNT(*) c FROM order_details").fetchone()["c"]
        print(f"    {n_orders} 单 / {n_details} 明细")

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    conn = get_conn()
    try:
        stats = {
            "suppliers": conn.execute("SELECT COUNT(*) c FROM suppliers").fetchone()["c"],
            "parts": conn.execute("SELECT COUNT(*) c FROM parts").fetchone()["c"],
            "inventory": conn.execute("SELECT COUNT(*) c FROM inventory").fetchone()["c"],
            "orders": conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"],
            "order_details": conn.execute("SELECT COUNT(*) c FROM order_details").fetchone()["c"],
            "eol_nrnd": conn.execute(
                "SELECT COUNT(*) c FROM parts WHERE lifecycle IN ('EOL','NRND')"
            ).fetchone()["c"],
            "low_stock": conn.execute(
                "SELECT COUNT(*) c FROM inventory WHERE currentQuantity < safetyStock"
            ).fetchone()["c"],
        }
    finally:
        conn.close()

    print("\n=== 种子数据统计 ===")
    for k, v in stats.items():
        print(f"  {k:16s} {v}")
    print(f"\n三件套: {len(triplets)} 组 × (1 合格 + 2 诱饵) = "
          f"{len(triplets) * 2} 个诱饵")
    print("\n完成。启动服务：uvicorn app.main:app --port 8081")


if __name__ == "__main__":
    main()
