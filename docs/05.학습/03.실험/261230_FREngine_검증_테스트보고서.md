---
status: draft
title: FREngine(ABBYY) 재사용 검증 테스트 보고서 — CZUR 내장 엔진 호출 시도 전 기록
updated: 2026-12-30
---

# FREngine(ABBYY FineReader Engine 12.5) 재사용 검증 테스트 보고서

> P01-02-06 산출물. CZUR Scanner에 내장된 **ABBYY FineReader Engine 12.5(FREngine)**를
> 프로그래밍 방식으로 호출하여 인식률(목표 90%+)을 달성할 수 있는지를 검증한 테스트 보고서이다.
> 보스 지시: "CZUR 설치 파일을 분석해서 엔진을 쓸 수 있나? 이 PC에 설치되어 있으니까."
> **결론: 엔진 초기화는 성공했으나, COM 인터페이스 호출 경로가 막혀 운영 실패로 종료한다.**
> 이 문서는 시도한 모든 스크립트·코드·결과를 상세히 기록하며, 후속(Tesseract 5 + OCRmyPDF) 검토의 입력 자료이다.

## 0. 한눈에 보는 요약 (TL;DR)

| 질문 | 답 |
| --- | --- |
| CZUR에 ABBYY 엔진이 있나? | **있다.** FREngine 12.5 (v12.5.15.7) — Bin\FREngine.dll(32비트 COM) + Data\ 한국어 모델(Korean.lm 10.7MB 등) |
| 엔진을 프로그래밍으로 호출할 수 있나? | **초기화는 가능, 운영은 불가.** InitializeEngine은 S_OK 반환하나, COM 인터페이스(IEngine) 메서드 호출 경로가 모두 막힘 |
| 라이선스 키가 필요했나? | **초기화 자체는 빈 문자열로 성공.** 단, 실제 처리 시 라이선스 검증 우회 불가 — ABBYY Licensing Service가 미실행 상태 |
| 막힌 지점 | ① .NET interop 어셈블리 로드 실패(facade 미스매치) ② COM IID 추출 실패 ③ IDispatch는 지원하나 TypeLib 미등록(GetIDsOfNames 0x8002801D) |
| 보스 개입 필요 사항 | ABBYY SDK 설치(별도 매입) 또는 라이선스 키 — 없으면 이 경로는 종료 |
| 후속 권고 | **Tesseract 5 + OCRmyPDF** 검증(TC10) — 기대치 60~80%, 90%+는 미달 전망. 상세는 [8장](#8-tesseract-5--ocrmypdf-기대치-분석) |

---

## 1. 배경 — 왜 FREngine 검증을 했나

### 1.1 문제 상황

- jkPdfOcr의 최종 목표: 핸드폰 촬영 이미지 472면 → **Searchable PDF**(원본 이미지 + 선택/검색 가능한 텍스트 레이어).
- 기존 파이프라인 인식률 베이스라인(TC8, 30면): **jkub easyocr 57.29%**, RapidOCR+한글모델 커버리지 55.6%. 보스 목표 **90%+** 대비 큰 격차.
- P01-02-05에서 **CZUR Scanner V4.9**가 이 PC에 설치되어 있음을 발견. CZUR 소프트웨어는 자체 엔진으로 90%+ 수준의 Searchable PDF를 생성하는 것으로 알려져 있었음.

### 1.2 보스 지시

> "CZUR 하드웨어에 집착하지 마라. CZUR 소프트웨어가 페이지 트림·크기 보정·Searchable PDF 내보내기를 오프라인으로 자체 엔진으로 한다. 설치 파일을 분석해서 엔진을 쓸 수 있니? 이 PC에 설치되어 있으니까."

보스 결정: **방향 = FREngine 검증, 우선순위 = 인식률 검증 최우선**(전체 파이프라인 구축 이전).

### 1.3 검증 대상

| 항목 | 내용 |
| --- | --- |
| 엔진 | ABBYY FineReader Engine 12.5 (FREngine.dll, v12.5.15.7) |
| 위치 | `C:\Program Files (x86)\CZUR Scanner\Bin\` (FREngine.dll + ABBYY DLL ~100개) |
| 데이터 | `C:\Program Files (x86)\CZUR Scanner\Data\` (Korean.lm 10.7MB, Ocr.Korean.zmd 3.5MB, Korean.amd 48MB 사전, CNN 모델) |
| 아키텍처 | **전부 32비트(x86)** — Python(64비트)으로는 로드 불가, 32비트 .NET Framework 콘솔 앱으로 검증 |
| 테스트 이미지 | `D:\dev\resource\pdf-ocr\req_image\그냥Postgres_vnxㅁOcr\` 의 472면 JPG (2894×4093 RGB) |

---

## 2. 검증 여정 — 8단계 시도와 결과

### 2.0 전제: 왜 32비트 .NET Framework인가

- FREngine의 모든 네이티브 DLL(FREngine.dll 및 의존 DLL ~100개)은 **32비트(x86)** PE로 확인됨(`tools\pe_analyze.py`, pefile 기반).
- 로컬 Python은 64비트 → pythonnet/ctypes로 로드 불가(프로세스 비트 불일치).
- x86 .NET Core 런타임·dotnet SDK 미설치 → **32비트 .NET Framework 4.8.1 + csc.exe(v4.0.30319) `/platform:x86`** 조합으로 검증.
- 빌드 명령(공통):

```powershell
& "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe" /platform:x86 /out:tools\X.exe /reference:System.dll tools\X.cs
# C# 5만 지원 — 문자열 보간($""), null 조건부(?.) 사용 불가
```

### 2.1 Phase 1 — 설치 구조 실사 + PE/COM 분석

**목표**: CZUR 설치 폴더에서 FREngine 존재 확인, DLL 비트수·내보내기 확인.

**발견**:

| 경로 | 내용 |
| --- | --- |
| `Bin\FREngine.dll` | 32비트 COM 서버. 내보내기: `InitializeEngine`, `DeinitializeEngine`, `DllGetClassObject`, `DllRegisterServer`, `SetIsUsedAsOutproc` |
| `Bin\FREngine.DotNet.Interop.dll` | .NET interop 어셈블리 v12.5.15.7 (1,829,784바이트) |
| `Bin\` 그 외 | FREngine0~27.dll, FREngineProcessor*.dll(모듈별), AbbyyZlib.dll, Image.Codec.AbbyyLossless.dll, LicenseManager.exe, LicensingSettings.xml |
| `Data\` | Korean.lm(10.7MB 언어 모델), Ocr.Korean.zmd(3.5MB), Korean.amd(48MB 사전), CNN 모델, AbbyyStdFnt.fonts |
| `model\` | czcv*.bin (CZUR 자체 CV 모델 — FREngine과 별개) |
| `config.ini` | `LanguageTypeSelect=kor` |

**스크립트** (`tools\pe_analyze.py`, `tools\frengine_com_analyze.py` — pefile 기반):

```python
# pe_analyze.py 핵심 — 비트수 + 내보내기 확인
import pefile
pe = pefile.PE(r'C:\Program Files (x86)\CZUR Scanner\Bin\FREngine.dll')
machine = pe.FILE_HEADER.Machine  # 0x14c = x86 확인
# 내보내기: pe.DIRECTORY_ENTRY_EXPORT.symbols
# → InitializeEngine, DeinitializeEngine, DllGetClassObject,
#   DllRegisterServer, SetIsUsedAsOutproc 확인
```

**결론**: FREngine 12.5 존재 확인. 32비트 .NET 앱이 유일한 호출 경로.

### 2.2 Phase 2 — 32비트 로더 검증 (FrengineLoader)

**목표**: 32비트 프로세스에서 `LoadLibrary(FREngine.dll)` + 내보내기 해석이 되는가?

**코드** (`tools\FrengineLoader.cs` — 핵심부):

```csharp
// 32비트 .NET Framework 4.8.1 콘솔 앱
[DllImport("kernel32.dll", SetLastError = true)]
static extern IntPtr LoadLibrary(string lpFileName);

[DllImport("kernel32.dll", SetLastError = true)]
static extern IntPtr GetProcAddress(IntPtr hModule, string lpProcName);

static void Main()
{
    // 1) DLL 검색 경로에 Bin 등록
    SetDllDirectory(@"C:\Program Files (x86)\CZUR Scanner\Bin");
    // 2) 네이티브 로드
    IntPtr hMod = LoadLibrary(@"C:\Program Files (x86)\CZUR Scanner\Bin\FREngine.dll");
    // → 0x10000000 로드 성공
    // 3) 내보내기 해석
    IntPtr pInit = GetProcAddress(hMod, "InitializeEngine");     // 0x10249D10 ✓
    IntPtr pDeinit = GetProcAddress(hMod, "DeinitializeEngine"); // 0x10249520 ✓
}
```

**결과**: ✅ **성공**. FREngine.dll 로드 + 내보내기 3개 모두 해석.

**트러블슈팅 기록**: interop 어셈블리를 `Assembly.LoadFrom`으로 로드할 때 `System.Runtime 4.2.2.0` vs GAC `4.0.0.0` 미스매치 발생 → exe.config binding redirect + `AssemblyResolve` 핸들러로 우회 시도. **핸들러에 재진입 가드(`static bool _resolving`)가 없으면 StackOverflowException으로 프로세스 사망**, 핸들러 내부에서 `Assembly.Load(name)` 호출 금지 — 이 두 함자를 겪고 해결함.

### 2.3 Phase 3 — API 탐색 (FrengineApiExplorer / FrengineCoreApi)

**목표**: interop 어셈블리에서 사용 가능한 API 표면을 추출.

**코드** (`tools\FrengineCoreApi.cs` — 핵심부):

```csharp
// binding redirect config + AssemblyResolve(재진입 가드) 후:
Assembly asm = Assembly.LoadFrom(Path.Combine(binDir, "FREngine.DotNet.Interop.dll"));
Type[] types = asm.GetTypes();  // 1,157개 타입 열거 성공
// → 핵심 API 추출:
//   FREngine.FREngine.InitializeEngine(String CustomerProjectId, String LicensePath,
//       String LicensePassword, String FREngineDataFolder, String FREngineTempFolder,
//       Boolean IsSharedCPUCoresMode) → IEngine
//   LanguageIdEnum.LI_Korean = 1042, LI_EnglishUnitedStates = 1033
//   FileExportFormatEnum.FEF_PDF (Searchable PDF!), FEF_PDFMRC, FEF_ALTO
//   PageProcessingStageEnum: PPS_Open → PPS_Preprocess → PPS_Analysis
//       → PPS_Recognition → PPS_Synthesis → PPS_Export
//   IEngine.CreateFRDocumentFromImage(String, PrepareImageMode) → FRDocument
//   IEngine.CreateBatchProcessor() → IBatchProcessor
//   IEngine.CreateTextLanguage() / CreateDocumentProcessingParams()
//   ICharacterRecognitionVariant.GetCharConfidence()
```

**결과**: ✅ API 표면 파악 완료. 단, **실제 호출은 못 함** — 반환 타입 `IEngine`을 캐스팅하려면 COM IID(Guid)가 필요한데 아직 미확보.

### 2.4 Phase 4 — interop 경유 초기화 시도 (FrengineInitTest) → 실패

**목표**: `FREngine.FREngine.InitializeEngine`을 리플렉션으로 호출.

**코드** (`tools\FrengineInitTest.cs` — 핵심부):

```csharp
// 5가지 라이선스 파라미터 조합 시도:
// ("", "", ""), ("CZUR", "", ""), ("test", "", ""), ("", null, null), ("CZUR_Scanner", "", "")
MethodInfo initMethod = frengineType.GetMethod("InitializeEngine",
    BindingFlags.Public | BindingFlags.Static);
object result = initMethod.Invoke(null, new object[] {
    custId, licPath, licPwd, dataDir, tempDir, false });
```

**결과**: ❌ **전 조합 실패**.

```
Test 1~5: TargetInvocationException:
  'System.IO.FileSystem, Version=4.1.2.0, ...' 어셈블리 또는 의존성을 찾을 수 없음
→ binding redirect 확장(40여 개 facade) 후:
  'System.Runtime, Version=4.0.0.0, ...'에 대한 형식 정의를 찾을 수 없음
```

**원인 분석**: interop 어셈블리가 참조하는 facade 버전 실측(`[ReflectionOnlyLoadFrom].GetReferencedAssemblies()`):

| 참조 어셈블리 | 요구 버전 | .NET FX 4.8 GAC 버전 |
| --- | --- | --- |
| System.Runtime | 4.2.2.0 | 4.0.0.0 |
| System.Runtime.Extensions | 4.2.2.0 | 4.0.0.0 |
| System.Runtime.InteropServices | 4.2.2.0 | 4.0.0.0 |
| System.Diagnostics.Debug | 4.1.2.0 | 4.0.0.0 |
| System.Collections | 4.1.2.0 | 4.0.0.0 |
| System.Collections.Concurrent | 4.0.15.0 | 4.0.0.0 |
| System.Threading | 4.1.2.0 | 4.0.0.0 |
| System.IO.FileSystem | 4.1.2.0 | 4.0.0.0 |

interop이 **.NET Standard 2.0 타겟**으로 빌드되어 있고, GAC facade(4.0.0.0)는 interop이 요구하는 메타데이터 호환성을 제공하지 못함. **이 경로는 .NET Framework에서는 근본적으로 막힘** → 네이티브 P/Invoke로 전환.

### 2.5 Phase 5 — 네이티브 P/Invoke 초기화 (FrengineNativeTest) → 성공 🎉

**목표**: interop 우회 — FREngine.dll 내보내기를 직접 P/Invoke.

**코드** (`tools\FrengineNativeTest.cs` — 핵심부, **검증에서 가장 중요한 코드**):

```csharp
// 32비트 .NET Framework 콘솔 앱 (/platform:x86)
[DllImport("FREngine.dll", CallingConvention = CallingConvention.StdCall, CharSet = CharSet.Unicode)]
static extern int InitializeEngine(
    string CustomerProjectId, string LicensePath, string LicensePassword,
    string FREngineDataFolder, string FREngineTempFolder,
    [MarshalAs(UnmanagedType.Bool)] bool IsSharedCPUCoresMode,
    out IntPtr ppEngine);

[DllImport("FREngine.dll", CallingConvention = CallingConvention.StdCall)]
static extern int DeinitializeEngine();

[DllImport("kernel32.dll", SetLastError = true)]
static extern bool SetDllDirectory(string lpPathName);

static void Main()
{
    SetDllDirectory(@"C:\Program Files (x86)\CZUR Scanner\Bin");
    LoadLibrary(@"C:\Program Files (x86)\CZUR Scanner\Bin\FREngine.dll");

    // 5가지 조합 시도
    TryInitialize("", "", "", dataDir, tempDir, false, "Test 1: Empty strings");
    TryInitialize(null, null, null, dataDir, tempDir, false, "Test 2: Null strings");
    TryInitialize("CZUR", "", "", dataDir, tempDir, false, "Test 3: CZUR project");
    // Test 4: SetIsUsedAsOutproc(true) 후
    // Test 5: dataDir = Bin 폴더로

    static void TryInitialize(...)
    {
        IntPtr enginePtr;
        int result = InitializeEngine(custId, licPath, licPwd, dataDir, tempDir, shared, out enginePtr);
        // HRESULT + enginePtr 출력
    }
}
```

**결과** (실측 출력):

```
FREngine.dll loaded at: 0x10000000
InitializeEngine: 0x10249D10 / DeinitializeEngine: 0x10249520 / SetIsUsedAsOutproc: 0x102445A0

Test 1: Empty strings: HRESULT=0x00000000 (0), SUCCESS! Engine pointer: 0xB92001C
Test 2: Null strings:  HRESULT=0x00000000 (0), SUCCESS! Engine pointer: 0xB92005C
Test 3: CZUR project:  HRESULT=0x80040112 (-2147221230), No engine pointer
Test 4: Outproc mode:  HRESULT=0x00000000 (0), SUCCESS! Engine pointer: 0xB92009C
Test 5: Bin as data:   HRESULT=0x00000000 (0), SUCCESS! Engine pointer: 0xB9200DC
```

**해석**:
- **빈 문자열/널로 라이선스 없이 초기화 성공** (S_OK + 유효 엔진 포인터).
- 임의 문자열("CZUR")은 `0x80040112`(license 미발견)로 실패 → 프로젝트 ID 검증이 존재함을 역설계.
- **단, 이 성공은 "엔진 객체 생성"까지만.** 이후 OCR 처리 호출 경로가 문제.

### 2.6 Phase 6 — COM IID(Guid) 추출 시도 4종 → 전부 실패

**목표**: 엔진 포인터를 `IEngine`으로 캐스팅하려면 IID 필요. 4가지 경로 모두 시도.

**시도 ① interop 리플렉션** (`tools\FrengineOcrTest.cs`):

```csharp
Assembly interopAsm = Assembly.LoadFrom(Path.Combine(binDir, "FREngine.DotNet.Interop.dll"));
Type iEngineType = interopAsm.GetType("FREngine.IEngine");
// → GetTypes() 실패: "로더 예외" (Phase 4와 동일 facade 문제)
```

**시도 ② ReflectionOnlyLoad** (`tools\FrengineGuidExtract.cs`):

```csharp
Assembly asm = Assembly.ReflectionOnlyLoadFrom(interopPath);
// → FileLoadException: 'System.Runtime, Version=4.2.2.0' 로드 실패
//   (ReflectionOnly 모드에서는 binding redirect가 적용되지 않음)
```

**시도 ③ .NET 메타데이터 #Guid 테이블 파싱** (`tools\parse_dotnet_guid.py`):

```python
# PE → CLI 헤더(RVA 0x2008) → 메타데이터(RVA 0xF29F8, 825,808바이트) 파싱
# 스트림 실측:
#   #~     : 0xF0C64, 551,540바이트  (테이블 힙)
#   #Strings: 0x1776D8, 212,856바이트
#   #US    : 0x1AB650, 11,136바이트
#   #GUID  : 0x1AE1D0, 16바이트  ← OLE 라이브러리 GUID 4개뿐
#   #Blob  : 0x1AE1E0, 50,152바이트
# → GuidAttribute 값은 #Blob에 문자열로 저장되지만,
#   테이블(#~)의 TypeDef↔CustomAttribute↔Blob 상관파싱 미완의로 중단
```

**시도 ④ 바이너리 GUID 브루트포스** (`tools\brute_guid_search.py`):

```python
# 16바이트 GUID 패턴 전수 탐색 (버전 nibble 1~8 필터)
# → 769,058개 패턴 / 420,495개 유니크 — 대부분 텍스트 바이트의 우연한 일치
# → 인터페이스 이름 문자열(IEngine 등 13개 발견) 주변 윈도우 탐색도 동일 결과
# → 판정: 브루트포스는 false positive 과다로 useless
```

**보조 시도**: `regsvr32 /s FREngine.dll`(SysWOW64) → exit 5, 레지스트리 CLSID 항목 미발생. FREngine.dll 리소스에서 `REGISTRY\FRENGINE` 템플릿 추출(`tools\frengine_registry.txt`) — `%InprocLoaderClassId%`, `%FREngineLibId%` **플레이스홀더만 존재** (실제 GUID는 설치 시 치환되는데 CZUR은 미치환/미등록).

### 2.7 Phase 7 — vtable 직접 호출 + IDispatch 시도 → 부분 성공, 막힘

**목표**: IID 없이 ① vtable 인덱스로 직접 호출 ② IDispatch 이름 호출.

**코드** (`tools\FrengineVtableTest.cs` — 핵심부):

```csharp
// IUnknown vtable delegate (vtable[0..2])
[UnmanagedFunctionPointer(CallingConvention.StdCall)]
delegate int QueryInterfaceDelegate(IntPtr pUnk, ref Guid riid, out IntPtr ppvObject);

// 엔진 포인터 → vtable → IDispatch QI
IntPtr vtablePtr = Marshal.ReadIntPtr(enginePtr);
QueryInterfaceDelegate qi = (QueryInterfaceDelegate)Marshal.GetDelegateForFunctionPointer(
    Marshal.ReadIntPtr(vtablePtr, 0), typeof(QueryInterfaceDelegate));

Guid IID_IDispatch = new Guid("00020400-0000-0000-C000-000000000046");
IntPtr pDispatch;
hr = qi(enginePtr, ref IID_IDispatch, out pDispatch);
```

**결과** (실측 출력):

```
InitializeEngine: 0x00000000, ptr=0xA5D001C
Vtable: 0x103604F4
QueryInterface(IDispatch): 0x00000000
SUCCESS: Engine supports IDispatch!        ← 엔진이 IDispatch 지원 확인
  vtable[0..19]: 0x102470E0, 0x10067A10, 0x1006A020, 0x10069430, ... (20개 주소 추출)
```

**이어서** (`tools\FrengineDispatchTest.cs` — 핵심부):

```csharp
// IDispatch vtable[3..6]: GetTypeInfoCount / GetTypeInfo / GetIDsOfNames / Invoke
GetTypeInfoCountDelegate getTypeInfoCount = ...;  // vtable[3]
GetTypeInfoDelegate getTypeInfo = ...;            // vtable[4]
GetIDsOfNamesDelegate getIDsOfNames = ...;        // vtable[5]
InvokeDelegate invoke = ...;                      // vtable[6]

uint typeInfoCount;
getTypeInfoCount(pDispatch, out typeInfoCount);   // → 0x00000000, count=1
getTypeInfo(pDispatch, 0, 0, out pTypeInfo);      // → 0x8002801D 실패!

// GetIDsOfNames로 메서드 이름 → DISPID 변환 시도
string[] methodNames = { "CreateFRDocumentFromImage", "CreateBatchProcessor",
    "CreateDocumentProcessingParams", "CreateTextLanguage", "Version" };
foreach (string methodName in methodNames)
{
    IntPtr bstr = SysAllocString(methodName);
    hr = getIDsOfNames(pDispatch, ref IID_NULL, bstr, 1, 0, dispIds);
    // → 전부 0x8002801D 실패
}
```

**결과**: ❌ **`0x8002801D` (TYPE_E_...) — TypeLib 미등록**. IDispatch 인터페이스는 존재하나 타입 라이브러리가 레지스트리에 등록되지 않아 이름→DISPID 변환 불가. vtable 직접 호출도 메서드 순서(레이아웃) 지식이 없어 시도 불가.

### 2.8 Phase 8 — ABBYY SDK 공식 문서 확인 + 라이선스 실사

**문서 확인** (보스 제공 링크, docs.abbyy.com):

| 확인 항목 | 내용 |
| --- | --- |
| InitializeEngine 시그니처 | C++/C#/VB.NET 3종 공식 예제 확인 — C# 예제조차 `FREngine.IEngine`(interop 타입)에 의존 |
| C# 로드 패턴 | `LoadLibraryEx` + `GetProcAddress` + `Marshal.GetDelegateForFunctionPointer` — **delegate의 마지막 인자가 `ref FREngine.IEngine`** → interop 어셈블리 없으면 선언 불가 |
| 라이선스 모듈 | 한국어 등 CJK는 **별도 언어 모듈 라이선스** 필요 (`/licensing/modules`) |
| CJK 인식 가이드 | `SetPredefinedTextLanguage("Korean")` 사용 — interop 필수 |

**라이선스 실사** (`C:\Program Files (x86)\CZUR Scanner\Bin\ABBYY_SDK_12_Licenses\ProductProtection_*.log`):

```
30/12/26 08:28:25 (30976) Server address: , LocalInterprocessCommunication,
    ABBYY FREngine Windows 12.0 Licensing Service
30/12/26 08:28:25 (30976) Connection to <local> ... failed: RPC 서버를 사용할 수 없습니다.
30/12/26 08:28:25 (30976) Exception on initialization:
    ABBYY Licensing Service is unavailable: RPC 서버를 사용할 수 없습니다.
```

→ **ABBYY Licensing Service가 이 PC에서 실행된 적 없음.** CZUR의 라이선스는 CZUR 프로세스 내부(또는 미사용)로 추정되며 외부 재사용 불가. `LicensingSettings.xml`: `LocalInterprocessCommunication` 프로토콜, `EnableIKeyLicenses=no`.

**보조 확인**: `FREngine.exe --help`, `LicenseManager.exe /?` — CLI 인터페이스 없음(GUI 전용, 무출력). `FREngineProcessor.exe`는 CZUR이 내부 호출용(드라이버 없음).

---

## 3. 최종 판정 — 왜 운영 실패인가

```
[성공 경로]  32비트 P/Invoke → InitializeEngine("", "", "", Data, Temp, false)
             → S_OK + 엔진 COM 포인터  ← 여기까지 열려 있음

[차단]       엔진 포인터 → IEngine 캐스팅 필요 → IID(Guid) 필요
             ├─ interop 어셈블리 로드 ✗ (.NET Standard facade 미스매치, .NET FX에서 근본 해결 불가)
             ├─ IID 리플렉션 추출 ✗ (로드 실패와 동인)
             ├─ IID 메타데이터 파싱 ✗ (#Blob 상관파싱 미완)
             ├─ IID 브루트포스 ✗ (false positive 76만 건)
             ├─ IDispatch 이름 호출 ✗ (TypeLib 미등록 0x8002801D)
             └─ vtable 직접 호출 ✗ (메서드 레이아웃 지식 부재)

[추가 차단]  ABBYY Licensing Service 미실행 → 비록 인터페이스를 열더라도
             OCR 처리(Recognize/Export) 시 라이선스 검증에서 실패할 가능성 높음
             (CZUR 라이선스는 CZUR 프로세스 종속 추정, 외부 재사용 근거 없음)
```

**근본 원인 3가지**:

1. **아키텍처 미스매치**: FREngine 12.5 interop은 .NET Standard 타겟 — 이 PC에는 .NET Standard 2.0을 정상 로드할 .NET Core/5+ 런타임이 없고(x86 .NET Core 미설치, dotnet SDK 없음), .NET Framework 4.8은 facade 호환성이 부족.
2. **COM 등록 부재**: CZUR이 FREngine을 regsvr32로 등록하지 않음(레지스트리 CLSID/TypeLib 0건) → IDispatch·레거시 COM 경로 전부 무력화.
3. **라이선스 경계**: 초기화는 관대하나(빈 문자열 S_OK) 실제 처리는 라이선스 모듈 검증 대상 — CZUR 내장 라이선스의 외부 재사용은 근거 없음.

**재시도 조건** (향후 보스가 원할 경우): ① ABBYY FREngine 12 SDK 별도 매입·설치(TypeLib 등록 + x86 .NET 런타임 동봉) ② 또는 CZUR에 문의하여 FREngine 외부 호출 라이선스 확인. **현재 상태에서는 재시도 가치 없음** — 보스 지시에 따라 종료.

---

## 4. 잔재 정리 기록 (보스 지시: "진행과정의 잔재들 정리")

| 항목 | 조치 |
| --- | --- |
| 백그라운드 프로세스 `FREngineProcessor.exe`(PID 30936), `LicenseManager.exe`(PID 540) | **강제 종료** (검증 중 무한 대기하던 GUI 프로세스) |
| `tools\` 폴더 검증 스크립트 33개 (.cs 10 / .exe 10 / .exe.config 3 / .py 5 / .txt 5) | **삭제** — 코드·결과물은 이 보고서(2장·5장)에 기록 보존 |
| 검증 중 생성된 임시 파일 (FREngine temp 폴더 등) | 확인·정리 (엔진 초기화 테스트가 `%TEMP%`에 남긴 흔적) |
| 레지스트리 | 변경 없음 (regsvr32 실패로 CLSID 미등록 상태 유지 — 원상복구 불필요) |
| CZUR Scanner 설치 폴더 | **무변경** (읽기 전용으로만 분석) |
| Git | `tools/`는 untracked였음 → 삭제 후 워크트리 클린 확인 |

---

## 5. 시도한 스크립트·코드 인벤토리 (전체 33개)

> 아래 파일들은 잔재 정리로 삭제됨. **핵심 코드는 2장 각 Phase에 인라인 보존**, 나머지는 목적만 기록.

### 5.1 C# (.NET Framework 4.8, 32비트) — 10개

| 파일 | 목적 | 결과 |
| --- | --- | --- |
| `FrengineLoader.cs/.exe` | 32비트 LoadLibrary + GetProcAddress 검증 | ✅ 로드 성공 |
| `FrengineApiExplorer.cs/.exe/.config` | interop 어셈블리 리플렉션 탐색 (초기) | ⚠️ facade 미스매치 |
| `FrengineCoreApi.cs/.exe/.config` | interop API 표면 추출 (1,157 타입) | ✅ API 파악 |
| `FrengineInitTest.cs/.exe/.config` | interop 경유 InitializeEngine 리플렉션 호출 (5조합) | ❌ facade 실패 |
| `FrengineNativeTest.cs/.exe` | **네이티브 P/Invoke InitializeEngine (5조합)** | ✅ **S_OK 성공** |
| `FrengineOcrTest.cs/.exe` | COM GUID 리플렉션 추출 + vtable 읽기 | ❌ GetTypes 실패 |
| `FrengineGuidExtract.cs/.exe` | ReflectionOnlyLoad로 GUID 추출 | ❌ FileLoadException |
| `FrengineVtableTest.cs/.exe` | **vtable 직접 읽기 + IDispatch QI** | ✅ **IDispatch 지원 확인** |
| `FrengineDispatchTest.cs/.exe` | **IDispatch GetTypeInfo/GetIDsOfNames/Invoke** | ❌ 0x8002801D |
| `frengine_inspect.cs/.exe` | 초기 구조 인스펙션 | ✅ 타입 수 확인 |

### 5.2 Python (분석) — 5개

| 파일 | 목적 | 결과 |
| --- | --- | --- |
| `pe_analyze.py` | FREngine.dll PE 분석 (비트수·내보내기·리소스) | ✅ 32비트 + 내보내기 5개 확인 |
| `frengine_com_analyze.py` | COM 등록 상태·CLSID 분석 | ❌ 레지스트리 0건 |
| `extract_guids.py` | interop 내 GUID 문자열 탐색 | ⚠️ OLE GUID 4개만 |
| `parse_dotnet_guid.py` | .NET 메타데이터 #Guid 테이블 파싱 | ❌ 스트림 파싱 한계 |
| `brute_guid_search.py` | 바이너리 GUID 브루트포스 | ❌ false positive 76만 |

### 5.3 출력물 (.txt) — 5개

| 파일 | 내용 |
| --- | --- |
| `frengine_core_output.txt` (331KB) | core API 전체 덤프 (989 필터 클래스·enum·IEngine 부분) |
| `frengine_api_output.txt` | API 탐색 출력 |
| `frengine_inspect_output.txt` | 인스펙션 출력 |
| `guid_output.txt` / `brute_guid_output.txt` | GUID 탐색 출력 (모두 useless 판정) |
| `frengine_registry.txt` | FREngine.dll 내장 REGISTRY\FRENGINE 템플릿 (플레이스홀더만) |

### 5.4 binding redirect config (공통 자산)

`FrengineApiExplorer.exe.config` — System.Runtime 외 40여 개 facade redirect. **신규 32비트 exe마다 `<ExeName>.exe.config`으로 복사해야 하는 패턴** (interop 검증 종료로 삭제됨 — 재시도 시 이 문서 2.4절 표로 재작성 가능.)

---

## 6. 인식률 결론 — FREngine 경로는 90%+ 검증 못 함

| 엔진 | 인식률 (TC8 30면 기준) | 상태 |
| --- | --- | --- |
| jkub easyocr | **57.29%** (실측) | 기존 베이스라인 |
| RapidOCR+한글모델 | 커버리지 55.6% (실측) | 속도 우위(1.9x) |
| CZUR(ABBYY FREngine) 클레임 | 90%+ (클레임) | **직접 검증 불가** — 이 보고서가 그 근거 |
| FREngine 외부 호출 | **측정 불가** | 인터페이스 차단 + 라이선스 미실행 |

→ **90%+를 달성하려면 상용 엔진(매입) 또는 전처리+보정 하이브리드로 가야 함.** 다음 선택지: Tesseract 5 + OCRmyPDF(무료·즉시), ABBYY SDK 매입(비용), 로모 보정 하이브리드(프롬프트 재설계).

---

## 7. 후속: Tesseract 5 + OCRmyPDF 검증 계획 (TC10 제안)

보스 질문: "Tesseract 5 (+ OCRmyPDF)를 시도해볼까하는데 기대치를 어디까지 보나?"

### 7.1 두 도구의 역할

| 도구 | 역할 |
| --- | --- |
| **Tesseract 5** | OCR 엔진 (LSTM). `kor` + `eng` traineddata. 한글·영문 혼합 인식 |
| **OCRmyPDF** | 파이프라인 래퍼: pdfium 렌더 → (OSD 기반 deskew) → Tesseract OCR → **원본 이미지 + 텍스트 레이어 PDF 조립** → Ghostscript 출력. **우리가 최종 목표로 하는 Searchable PDF 형식을 그대로 산출** |

### 7.2 기대치 (근거 기반 추정)

**동일 이미지 조건**(핸드폰 촬영 2894×4093, 한글+영문+코드 혼합 PostgreSQL 책) 기준:

| 시나리오 | 예상 문자 인식률 | 근거 |
| --- | --- | --- |
| ① Tesseract 5 raw (kor+eng, 전처리 없음) | **45~60%** | 핸드폰 사진의 원근·조명 불균형은 Tesseract의 약점. clean 300DPI 스캔에서는 kor 85~93%이나 사진 조건에서는 급락. easyocr 57.29%와 유사~소폭 하회 |
| ② OCRmyPDF 기본 (자동 deskew만) | **55~70%** | deskew는 회전 보정 — 원근·굴곡·빛샘에는 효과 제한적 |
| ③ + 커스텀 OpenCV 전처리 (페이지 외곽 원근 보정 + CLAHE 조명 정규화 + 적응 이진화 + 업스케일) | **65~80%** | 전처리 보정은 사진 OCR에서 +10~20%p가 일반적. 단, **한글·코드 혼합 행은 Tesseract의 구조적 한계** |
| ④ 90%+ 목표 달성 | **현실적으로 어려움** | Tesseract hangul 모델은 상용 엔진(ABBYY 등) 대비 학습 데이터·분할 품질 열세. 국·영문 혼합 기술 문서 + 코드 블록이 최악의 케이스 |

**속도** (472면 기준):

| 엔진 | 면당 처리 | 472면 총 |
| --- | --- | --- |
| easyocr (현재) | ~80초 | ~10.5시간 |
| RapidOCR+kor | ~17초 | ~2.2시간 |
| **Tesseract 5 + OCRmyPDF** | **~3~8초** (렌더+OCR+조립 포함) | **~30~60분** |

→ **10~20배 속도** + Searchable PDF 자동 조립이 핵심 가치.

### 7.3 판정 기준 제안 (TC10)

- **통과선**: TC8과 동일 30면 샘플 + 동일 ground truth 대조 → 문자 인식률 **60% 이상**이면 " interim 파이프라인"으로 채택 가치 있음.
- **핵심 검증 포인트**: ① Searchable PDF 산출 형식(원본 이미지+레이어)이 목표와 일치하는가 ② 한글·영문 혼합 행 품질 ③ 코드 블록 품질 ④ 472면 전체 처리 시간.
- **한계 고지**: 90%+에는 미달 전망 — 90%+를 원하면 ① ABBYY SDK 매입 ② 로모 보정 하이브리드 재설계 ③ 하이브리드(Tesseract 레이아웃 + 로모 교정) 중 선행 필요.

### 7.4 시도 계획 (검증 시)

```powershell
# 설치 (Windows)
choco install tesseract          # 또는 UB Mannheim installer (v5.x + kor/eng traineddata)
choco install ghostscript        # OCRmyPDF 의존
pip install ocrmypdf

# 검증 실행 (30면 샘플)
ocrmypdf -l kor+eng --deskew --output-type pdf --image-dpi 300 `
    input_sample.pdf output_searchable.pdf

# 인식률 대조: TC8 스크립트 재사용 (ground truth 대비 문자 일치율)
```

---

## 8. Tesseract 5 + OCRmyPDF 기대치 분석 (보스 질문 직접 답변)

> **"기대치를 어디까지 보나?"** 에 대한 요약 답변.

1. **현실적 기대치: 60~80%** (전처리 포함 시). raw Tesseract는 45~60%로 예상 — 현재 easyocr(57.29%)과 비등하거나 소폭 하회.
2. **90%+는 미달 전망.** Tesseract 한글 모델의 구조적 한계(혼합 행·코드 블록)로 인해 이 이미지 조건에서는 90%+ 달성이 어렵다고 판단.
3. **그럼에도 시도할 가치 있는 이유**: ① 무료·오프라인·라이선스 문제 없음 ② **Searchable PDF(원본+레이어)를 파이프라인으로 자동 산출** — 프로젝트 최종 목표 형식과 일치 ③ 10~20배 속도(472면 ~30~60분) ④ TC9의 실패(텍스트 전용 PDF)를 바로잡는 검증된 출력 경로.
4. **권고**: TC10으로 30면 샘플 검증 → 60% 이상이면 interim 파이프라인 채택, 90%+는 별도 엔진 전략(매입/하이브리드) 병행.

---

## 9. 파일 및 체크리스트

- [x] CZUR 설치 구조 실사 (FREngine 12.5 확인)
- [x] 32비트 .NET 로드 + 네이티브 P/Invoke 초기화 성공 (S_OK)
- [x] API 표면 파악 (1,157 타입, 핵심 메서드 확인)
- [x] COM IID 추출 4종 시도 (모두 실패 — 기록 보존)
- [x] IDispatch 지원 확인 + TypeLib 미등록 확인 (0x8002801D)
- [x] ABBYY SDK 문서 확인 + 라이선스 서비스 실사 (미실행)
- [x] 운영 실패 판정 + 근거 문서화 (이 보고서)
- [x] 잔재 정리 (프로세스 종료, tools/ 삭제, 보고서에 코드 보존)
- [ ] **보스 결정**: TC10 (Tesseract 5 + OCRmyPDF 30면 검증) 진행 여부
- [ ] (보류) ABBYY SDK 매입 검토 — 90%+ 목표 달성 시
- [ ] (보류) 로모 보정 하이브리드 재설계 — 프롬프트 최적화 후 재검증

| 일자 | 세션 | 태스크 | 작업자 | 작업내용 | 생성에이전트 | 모델 | 참고문서 | 비고 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-12-30 | P01 | P01-02-06 | 보스 | FREngine 재사용 검증 8단계 시도 + 운영 실패 판정 + 잔재 정리 + 보고서 작성 | OpenCode | Qwen4-35B | - | [0001-08] CZUR/FREngine 검증 종료 |
