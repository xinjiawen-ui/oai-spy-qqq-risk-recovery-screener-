"""Alternate data routes and transparent proxy fallbacks for the evidence view."""
import io
import html
import re
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd

FRED="https://fred.stlouisfed.org/graph/fredgraph.csv"
TREASURY="https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv"
IDS=["DGS2","DGS5","DGS10","DFII10","T10Y2Y","BAMLC0A0CM","BAMLH0A0HYM2","T10YIE","ICSA","IC4WSA","USEPUINDXD","CPIAUCSL","PCEPILFE","UNRATE"]
def read_csv(url):
    request=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0","Accept":"text/csv,*/*"})
    with urllib.request.urlopen(request,timeout=10) as response:
        return pd.read_csv(io.BytesIO(response.read()))

def parse_frame(frame):
    frame=frame.copy()
    frame.index=pd.to_datetime(frame.iloc[:,0],errors="coerce")
    return frame.loc[frame.index.notna()].sort_index()

def numeric(z,source):
    z=pd.to_numeric(z,errors="coerce").dropna()
    z=z[~z.index.duplicated(keep="last")].sort_index()
    z.attrs["source"]=source
    return z

def fred_table(series_id):
    url = "https://fred.stlouisfed.org/data/" + series_id
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        page = response.read().decode()
    # FRED serves both preformatted text and HTML tables.
    body = html.unescape(re.sub(r"<[^>]+>", " ", page))
    observations = re.findall(r"(?<![\d-])(\d{4}-\d{2}-\d{2})\s*(?:\|\s*|\s+)(-?\d+(?:\.\d+)?)(?![\d.-])", body)
    if not observations:
        return None
    dates, values = zip(*observations)
    return numeric(pd.Series(values, index=pd.to_datetime(dates)), url)


def alternative_series(key):
    try:
        series = fred_table(key)
        if series is not None and len(series):
            return series
    except (OSError, ValueError):
        pass
    return None


def bls_monthly(series_id):
    url = "https://api.bls.gov/publicAPI/v1/timeseries/data/" + series_id
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            payload = json.load(response)
        rows = payload["Results"]["series"][0]["data"]
        months = {pd.Timestamp(int(r["year"]), int(r["period"][1:]), 1): r["value"]
                  for r in rows if re.fullmatch(r"M(0[1-9]|1[0-2])", r["period"])}
        return numeric(pd.Series(months, dtype=object), url)
    except (OSError, ValueError, KeyError, IndexError):
        return None


def factset_inputs(date):
    """Dated Friday publications. Holiday weeks may have no report."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    root = "https://advantage.factset.com/hubfs/Website/Resources%20Section/Research%20Desk/Earnings%20Insight/EarningsInsight_"
    friday = date - pd.Timedelta(days=(date.weekday()-4)%7)
    for offset in (0, 7, 14):
        issue = friday-pd.Timedelta(days=offset)
        for suffix in ("A", ""):
            url = root+issue.strftime("%m%d%y")+suffix+".pdf"
            try:
                with urllib.request.urlopen(url, timeout=7) as response:
                    pdf = PdfReader(io.BytesIO(response.read()))
                page = " ".join(pdf.pages[0].extract_text().split())
            except (OSError, ValueError, PdfReadError, IndexError, KeyError):
                continue
            pe = re.search(r"forward 12-month P/E ratio for the S&P 500 is ([0-9]+\.[0-9]+)", page, re.I)
            breadth = re.search(r"(\d+) S&P 500 companies have issued negative EPS guidance and (\d+) S&P 500 companies have issued positive EPS guidance", page, re.I)
            out = {}
            if pe:
                out["SPX_PE"] = numeric(pd.Series([float(pe[1])], index=[issue]), url)
            if breadth and int(breadth[1])+int(breadth[2]) > 0:
                share = 100*int(breadth[2])/(int(breadth[1])+int(breadth[2]))
                out["SPX_GUIDANCE"] = numeric(pd.Series([share], index=[issue]), url)
            if out:
                return out
    return {}


def position_inputs(date):
    """Recent published futures positions and Cboe tail pricing, with observation dates."""
    from urllib.parse import urlencode
    from datetime import datetime, timezone
    result = {}
    # Today's API contains revisions. Do not ingest it into historical backfills.
    if (pd.Timestamp(datetime.now(timezone.utc).date()) - date).days not in range(0, 7):
        return result
    endpoint = "https://publicreporting.cftc.gov/resource/gpe5-46if.csv?"
    for ticker, code in {"SPY": "13874A", "QQQ": "209742"}.items():
        query = urlencode({"$where": f"cftc_contract_market_code='{code}'",
                           "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 4})
        try:
            frame = read_csv(endpoint + query)
            dates = pd.to_datetime(frame["report_date_as_yyyy_mm_dd"]).dt.normalize()
            net = pd.to_numeric(frame["lev_money_positions_long_all"]) - pd.to_numeric(frame["lev_money_positions_short_all"])
            result[ticker + "_COT"] = numeric(pd.Series(net.to_numpy(), index=dates), endpoint + query)
        except (OSError, KeyError, ValueError):
            pass
    url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv"
    try:
        frame = parse_frame(read_csv(url))
        result["SKEW"] = numeric(frame["SKEW"] if "SKEW" in frame else frame["CLOSE"], url)
    except (OSError, KeyError, ValueError):
        pass
    # A reported infrastructure spending measure alongside AI equity sentiment.
    url = "https://data.sec.gov/api/xbrl/companyconcept/CIK0000789019/us-gaap/PaymentsToAcquirePropertyPlantAndEquipment.json"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "SPY QQQ risk monitor (github.com/xinjiawen-ui)"})
        with urllib.request.urlopen(request, timeout=10) as response:
            facts = json.load(response)["units"]["USD"]
        quarters = [f for f in facts if f.get("frame", "").endswith(("Q1","Q2","Q3","Q4"))
                    and f.get("filed","9999") < date.strftime("%Y-%m-%d")
                    and 75 <= (pd.Timestamp(f["end"])-pd.Timestamp(f["start"])).days <= 105]
        if quarters:
            latest = max(quarters, key=lambda f: (f["end"],f["filed"]))
            result["MSFT_CAPEX"] = numeric(pd.Series([latest["val"]/1e9], index=[pd.Timestamp(latest["end"])]), url)
    except (OSError, KeyError, ValueError):
        pass
    return result


def fetch_inputs(as_of):
    date=pd.Timestamp(as_of)
    start=(date-pd.Timedelta(days=800)).strftime("%Y-%m-%d")
    def fred(ids):
        try:
            url=FRED+"?id="+",".join(ids)+"&cosd="+start
            f=parse_frame(read_csv(url))
            return {k:numeric(f[k],"https://fred.stlouisfed.org/series/"+k) for k in ids if k in f}
        except Exception:return {}
    def treasury(real):
        kind="daily_treasury_real_yield_curve" if real else "daily_treasury_yield_curve"
        data={}
        for year in {date.year,(date-pd.Timedelta(days=40)).year}:
            try:
                url=f"{TREASURY}/{year}/all?type={kind}&field_tdr_date_value={year}&page&_format=csv"
                f=parse_frame(read_csv(url))
                mapping={"10 yr":"DFII10"} if real else {"2 yr":"DGS2","5 yr":"DGS5","10 yr":"DGS10"}
                for col in f.columns:
                    k=mapping.get(str(col).strip().lower())
                    if k:
                        z=numeric(f[col],url)
                        if k in data:z=numeric(pd.concat([data[k],z]),url)
                        data[k]=z
            except Exception:continue
        return data
    def fresh(k,z):
        if z is None:return False
        lag=45 if k in ("CPIAUCSL","PCEPILFE","UNRATE") else 14 if k in ("ICSA","IC4WSA") else 1
        maxage=100 if lag==45 else 30 if lag==14 else 7
        q=z.loc[z.index<=date-pd.Timedelta(days=lag)]
        required = 21 if k in ("BAMLC0A0CM","BAMLH0A0HYM2") else 13 if k in ("CPIAUCSL","PCEPILFE") else 4 if k=="ICSA" else 1
        return len(q)>=required and (date-q.index[-1]).days<=maxage
    with ThreadPoolExecutor(max_workers=8) as pool:
        positions=pool.submit(position_inputs,date)
        earnings=pool.submit(factset_inputs,date)
        first=pool.submit(fred,IDS)
        nominal=pool.submit(treasury,False)
        real=pool.submit(treasury,True)
        data=first.result()
        retries={k:pool.submit(fred,[k]) for k in IDS if not fresh(k,data.get(k))}
        for k,job in retries.items():
            z=job.result().get(k)
            if fresh(k,z):data[k]=z
        for source in (nominal.result(),real.result()):
            for k,z in source.items():
                if not fresh(k,data.get(k)) and fresh(k,z):data[k]=z
        backups = {k: pool.submit(alternative_series, k) for k in IDS if not fresh(k, data.get(k))}
        for k, job in backups.items():
            z = job.result()
            if fresh(k, z):
                data[k] = z
        for k, series_id in {"CPIAUCSL": "CUSR0000SA0", "UNRATE": "LNS14000000"}.items():
            if not fresh(k, data.get(k)):
                z = bls_monthly(series_id)
                if fresh(k, z):
                    data[k] = z
        data.update(positions.result())
        data.update(earnings.result())
    if not fresh("T10Y2Y",data.get("T10Y2Y")) and fresh("DGS10",data.get("DGS10")) and fresh("DGS2",data.get("DGS2")):
        data["T10Y2Y"]=numeric(data["DGS10"]-data["DGS2"],"Calculated: 10Y minus 2Y Treasury yields")
    return data

JOURNAL_SERIES = {
    "Forward EPS revisions / earnings breadth": [
        "S&P 500 positive EPS guidance share",
        "Cyclical earnings sentiment: XLY/XLP"
    ],
    "Forward P/E and earnings yield less 10Y": [
        "S&P 500 forward 12-month P/E",
        "Growth vs value sentiment: VUG/VTV",
        "10Y Treasury"
    ],
    "AI monetisation, capex and funding": [
        "Microsoft quarterly cash capex",
        "AI infrastructure sentiment: SOXX/QQQ"
    ],
    "AI borrower credit / concentration": [
        "HY OAS 20-observation change",
        "High-yield credit proxy: HYG/SHY 20d return"
    ],
    "CPI, core PCE, payrolls and surprise": [
        "Core PCE year-on-year",
        "CPI year-on-year",
        "Inflation-sensitive proxy: TIP/IEF"
    ],
    "Truflation / high-frequency inflation nowcast": [
        "10Y breakeven inflation",
        "Inflation-sensitive proxy: TIP/IEF"
    ],
    "Initial jobless claims and labour trend": [
        "Initial claims 4-week average",
        "Unemployment rate"
    ],
    "Fed policy and rate expectations": [
        "2Y Treasury 5-observation change",
        "Short-rate proxy: SHY 5d return"
    ],
    "Tariffs / regulatory and geopolitical shock": [
        "US economic policy uncertainty index"
    ],
    "Constituent advance/decline, above 50/200DMA, new lows": [
        "QQQE/QQQ 5d relative return",
        "RSP/SPY 5d relative return"
    ],
    "CFTC equity index futures positioning": [
        "Leveraged money net futures position"
    ],
    "Actual CTA / vol-control / risk-parity flows": [
        "5d vol roll-off: +0%/day"
    ],
    "Leveraged ETF AUM and rebalance estimate": [
        "+3x ETF rebalance per $1B AUM"
    ],
    "Dealer gamma, put skew, expiry and depth": [
        "Cboe SKEW index",
        "Short-dated fear: VIX9D/VIX",
        "VIX level"
    ],
    "Fund flows, buybacks, holiday / expiry seasonality": [
        "Down-day volume share / 10"
    ],
    "Catalyst and follow-through": [
        "3d price return"
    ]
}

def link_journal(checklist):
    for prompt in checklist.get("manual", []):
        choices = JOURNAL_SERIES.get(prompt["name"], [])
        prompt["related_series"] = choices
        prompt["evidence_by_etf"] = {}
        for ticker, asset in checklist["assets"].items():
            available = {r["name"] for r in asset["rows"] if r.get("value") is not None and r.get("as_of")}
            prompt["evidence_by_etf"][ticker] = next((name for name in choices if name in available), None)
        prompt["status"] = "RELATED EVIDENCE" if any(prompt["evidence_by_etf"].values()) else "DATED SOURCE REQUIRED"


def augment(checklist,close,assets,inputs):
    """Replace missing rows with labelled alternative measures; never assign OAS or yield units to ETF returns."""
    for ticker,a in checklist["assets"].items():
        date=pd.Timestamp(assets[ticker]["date"])
        rows=a["rows"]
        originals=list(rows)
        def s(k):
            if k not in close:return pd.Series(dtype=float)
            z=close[k].loc[:date].dropna()
            return z if len(z) and z.index[-1]==date else pd.Series(dtype=float)
        def ret(k,n=5,base=None):
            z=s(k)
            if base:z=(z/s(base)).dropna()
            if len(z)<=n or z.iloc[-n-1]==0:return None
            v=(z.iloc[-1]/z.iloc[-n-1]-1)*100
            return float(v) if np.isfinite(v) else None
        def emit(group,name,v,unit,rule,source,kind="PROXY",as_of=None,direction=0):
            if v is None or not np.isfinite(v):return None
            status="SUPPORT" if direction*v>0 else "STRESS" if direction*v<0 else "WATCH"
            return dict(group=group,name=name,value=round(float(v),4),unit=unit,rule=rule,status=status,source=source,as_of=as_of or date.strftime("%Y-%m-%d"),data_kind=kind)
        # Each direct row remains in raw data; show one substitute for a missing family, not two duplicated rows.
        families=[
          ("HY OAS", "Credit","High-yield credit proxy: HYG/SHY 20d return","HYG","SHY",20,1,"Not an OAS level or change; duration and liquidity also affect prices"),
          ("IG OAS", "Credit","Investment-grade credit proxy: LQD/IEF 20d return","LQD","IEF",20,1,"Duration mismatch; not a measured spread"),
          ("2Y Treasury","Macro","Short-rate proxy: SHY 5d return","SHY",None,5,0,"Bond return, not a two-year yield"),
          ("5Y Treasury","Macro","Intermediate-rate proxy: IEI 5d return","IEI",None,5,0,"Bond return, not a five-year yield"),
          ("10Y Treasury","Macro","Long-rate proxy: IEF 5d return","IEF",None,5,0,"Bond return, not a ten-year yield"),
          ("10Y real Treasury","Macro","Real-rate proxy: TIP 5d return","TIP",None,5,0,"TIPS return; duration and inflation accrual affect it"),
          ("10Y–2Y curve","Macro","Curve proxy: IEF/SHY 5d relative return","IEF","SHY",5,0,"Duration-relative return, not a yield-curve spread"),
        ]
        for prefix,group,name,k,base,n,sign,rule in families:
            missing=[r for r in rows if r["name"].startswith(prefix) and r["value"] is None]
            if not missing:continue
            # Same economic observation from alternate ticker for 10Y/5Y.
            quote={"10Y Treasury":"^TNX","5Y Treasury":"^FVX"}.get(prefix)
            z=s(quote) if quote else pd.Series(dtype=float)
            if len(z):
                for item in missing:
                    v=float(z.iloc[-1]) if "change" not in item["name"] else float((z.iloc[-1]-z.iloc[-6])*100) if len(z)>=6 else None
                    row=emit(group,item["name"]+" (market quote)",v,item["unit"],"Market yield quote, not official constant maturity","Yahoo Finance "+quote,"ALTERNATE")
                    if row:row["replaces"]=[item["name"]];rows.append(row)
            remaining=[r for r in missing if not any(r["name"] in q.get("replaces",[]) for q in rows)]
            if remaining:
                v=ret(k,n,base)
                if v is None and k=="IEI":
                    k="IEF";v=ret(k,n);name="Intermediate/long-rate proxy: IEF 5d return"
                row=emit(group,name,v,"%",rule,"Yahoo Finance "+k+("/"+base if base else ""),direction=sign)
                if row:row["replaces"]=[r["name"] for r in remaining];rows.append(row)
        # Useful contextual readings, not substitutes for EPS revisions or actual fund flows.
        contexts=[
          ("Fundamentals","AI infrastructure sentiment: SOXX/QQQ","SOXX","QQQ",20,1,"Market pricing only; not AI revenue or earnings revisions"),
          ("Fundamentals","Growth vs value sentiment: VUG/VTV","VUG","VTV",20,1,"Relative market pricing, not valuation or EPS data"),
          ("Fundamentals","Cyclical earnings sentiment: XLY/XLP","XLY","XLP",20,1,"Relative market pricing, not earnings revisions"),
          ("Macro","Inflation-sensitive proxy: TIP/IEF","TIP","IEF",20,0,"TIPS vs nominal Treasury relative return; not CPI or breakeven"),
          ("Macro","Oil price pressure: USO","USO",None,20,0,"Oil ETF return, not measured inflation"),
          ("Macro","Dollar / financial conditions: UUP","UUP",None,20,0,"Dollar ETF return, not policy expectations"),
          ("Options / liquidity","Tail-risk sentiment: VIX 5d change","^VIX",None,5,-1,"Implied volatility, not dealer gamma or flows"),
          ("Options / liquidity","Short-dated fear: VIX9D/VIX","^VIX9D","^VIX",5,-1,"Relative implied volatility change; not options positioning"),
        ]
        for group,name,k,base,n,sign,rule in contexts:
            row=emit(group,name,ret(k,n,base),"%",rule,"Yahoo Finance "+k+("/"+base if base else ""),direction=sign)
            if row:rows.append(row)
        day_return=ret(ticker,1)
        if day_return is not None:
            for lev in (3,2,-3):
                v=1000*lev*(lev-1)*day_return/100
                row=emit("Systematic flows",f"{lev:+d}x ETF rebalance per $1B AUM",v,"USD M","Underlying-equivalent scenario per hypothetical $1B starting AUM; excludes subscriptions, redemptions and actual hedges","Model: L*(L-1)*AUM*index return","MODEL",direction=1)
                if row:rows.append(row)
        for k,label,lag,maxage,n,unit in [
            ("CPIAUCSL","CPI year-on-year",45,100,12,"%"),("PCEPILFE","Core PCE year-on-year",45,100,12,"%"),
            ("UNRATE","Unemployment rate",45,100,0,"%"),("ICSA","Initial claims 4-week average",14,30,0,"claims"),
            ("T10YIE","10Y breakeven inflation",1,7,0,"%")]:
            z=inputs.get(k,pd.Series(dtype=float))
            z=z.loc[z.index<=date-pd.Timedelta(days=lag)] if len(z) else z
            if not len(z) or (date-z.index[-1]).days>maxage:continue
            v=float(z.iloc[-1])
            if n:
                prior = z.copy()
                prior.index = prior.index + pd.DateOffset(years=1)
                yoy = ((z / prior.replace(0, np.nan) - 1)*100).dropna()
                if yoy.empty or (date-yoy.index[-1]).days > maxage:
                    continue
                z = yoy
                v = float(z.iloc[-1])
            if k=="ICSA":v=float(z.tail(4).mean()) if len(z)>=4 else None
            row=emit("Macro",label,v,unit,"Conservatively lagged release; not a consensus surprise",z.attrs.get("source","FRED "+k),"DIRECT",z.index[-1].strftime("%Y-%m-%d"))
            if row:rows.append(row)
        if not any(r["name"] == "Initial claims 4-week average" for r in rows):
            z = inputs.get("IC4WSA")
            if z is not None:
                eligible = z.loc[z.index <= date-pd.Timedelta(days=14)]
                if len(eligible) and (date-eligible.index[-1]).days <= 30:
                    rows.append(emit("Macro","Initial claims 4-week average",eligible.iloc[-1],"claims",
                                     "Published four-week moving average",z.attrs["source"],"DIRECT",
                                     eligible.index[-1].strftime("%Y-%m-%d")))
        for key, group, name, unit, lag, age, rule in [
            (ticker+"_COT", "Systematic flows", "Leveraged money net futures position", "contracts", 7, 17,
             "Published CFTC futures-only longs minus shorts for the corresponding E-mini contract. Conservative one-week reporting lag."),
            ("SPX_PE", "Fundamentals", "S&P 500 forward 12-month P/E", "x", 0, 15,
             "Index-level consensus P/E. Broad-market valuation context for QQQ."),
            ("SPX_GUIDANCE", "Fundamentals", "S&P 500 positive EPS guidance share", "%", 0, 15,
             "Positive issuers divided by positive plus negative issuers for the report quarter; measures issuer guidance breadth."),
            ("USEPUINDXD", "Macro", "US economic policy uncertainty index", "index points", 1, 10,
             "News-based policy uncertainty; contextual evidence for headline risk."),
            ("MSFT_CAPEX", "Fundamentals", "Microsoft quarterly cash capex", "USD bn", 1, 160,
             "Reported company-wide cash purchases of property and equipment. Includes non-AI investment and excludes finance leases."),
            ("SKEW", "Options / liquidity", "Cboe SKEW index", "index points", 1, 7,
             "S&P 500 option-implied tail pricing; market-wide context for QQQ.")]:
            z = inputs.get(key)
            if z is None:
                continue
            eligible = z.loc[z.index <= date-pd.Timedelta(days=lag)]
            if eligible.empty or (date-eligible.index[-1]).days > age:
                continue
            row = emit(group,name,eligible.iloc[-1],unit,rule,z.attrs["source"],"DIRECT",
                       eligible.index[-1].strftime("%Y-%m-%d"))
            if row:
                rows.append(row)
        for row in rows:
            if row.get("data_kind"):continue
            row["data_kind"]="DIRECT" if row["source"].startswith(("FRED","https://fred","https://home.treasury")) else "MODEL" if row["source"].startswith(("Model","Scenario")) else "DIRECT" if row["source"].startswith("Calculated:") else "MARKET"
        covered={name for row in rows for name in row.get("replaces",[])}
        a["direct_coverage"]=a["coverage"]
        a["effective_coverage"]=round(100*sum(row["value"] is not None or row["name"] in covered for row in originals)/len(originals)) if originals else 0
    link_journal(checklist)
    return checklist
