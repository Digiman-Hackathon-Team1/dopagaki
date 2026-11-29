import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { MotionConfig } from 'motion/react';
import { Toaster, toast } from 'sonner';
import 'sonner/dist/styles.css';
import { Share2, Smartphone } from 'lucide-react';
import dopagakiMarkUrl from '@/assets/dopagaki-mark.png';
import rawDataset from '@/data/prices.json';
import rawNaverFx from '@/data/naver-fx.json';
import type {
  AreaId,
  ComputedRow,
  GeoPoint,
  Lang,
  NaverFxSnapshot,
  PriceDataset,
  SortId,
  TraitFilterId
} from '@/types.ts';
import {
  buildRankedRows,
  hasMeaningfulLocationChange,
  isPointInSouthKorea
} from '@/lib/calc.ts';
import { readSiteLanguage, saveSiteLanguage } from '@/lib/site-language';
import { getCopy } from '@/lib/i18n.ts';
import { triggerHaptic } from '@/lib/fluid.ts';
import { createBrandDopamineBurst } from '@/components/dopamine-burst.ts';
import {
  buildAsideRejuranQrUrl,
  buildClinicUrl,
  detectAppBasePath,
  getMenuPickerLabel,
  loadSavedClinicIds,
  loadSavedClinicPlans,
  parseRoute,
  removeSavedClinic,
  restoreSavedClinics,
  saveClinicPlan,
  toggleSavedClinicId,
  type SavedClinicPlan
} from '@/lib/clinic-helpers.ts';
import {
  TRAIT_FILTERS,
  matchesTraitFilters,
  normalizeTraitFilters,
  toggleTraitFilters
} from '@/data/brand-reviews.ts';
import { SvgIcon } from '@/components/SvgIcon.tsx';
import { ClinicPageView } from '@/components/ClinicPageView.tsx';
import { BrandGroupList } from '@/components/BrandGroupList.tsx';
import { TreatmentInfoView } from '@/components/TreatmentInfoView.tsx';
import { AgentConsultView } from '@/components/AgentConsultView.tsx';
import { useAgentChat } from '@/components/agent/useAgentChat';
import { SavedClinicsView } from '@/components/SavedClinicsView.tsx';
import { MenuEmoji } from '@/components/emoji.tsx';
import QRCode from 'qrcode';
import { analyticsEnabled, track } from '@/lib/analytics.ts';
import { FilterSheet, countActiveFilters, type FilterChip } from '@/components/FilterSheet.tsx';
import {
  DetailDrawerModal,
  GuideDrawerModal,
  ShareQrModal
} from '@/components/Modals.tsx';
import { AnimatedBackground } from '@/components/motion-primitives/animated-background.tsx';

const dataset = rawDataset as unknown as PriceDataset;
const TOTAL_CLINIC_COUNT = dataset.places.length;
const TOTAL_BRAND_COUNT = new Set(dataset.places.map((p) => p.brandJa)).size;
const initialNaverFx = rawNaverFx as unknown as NaverFxSnapshot;


const SESSION_LOC_KEY = 'dopagaki_user_loc_v1';

// 개발용 주소 /agent-dev는 실제 앱을 AI 상담 탭으로 연다. 따로 만든 화면이 없어 상담 탭과 늘 같다.
// 개발 서버에서는 항상, 배포 빌드에서는 VITE_AGENT_DEV=true일 때만 받는다.
// 앱 경로 규칙(병원 상세 /clinic/...)이 그대로 맞도록, 앱 기준 경로를 정하기 전에 주소를 '/'로 바꾼다.
const AGENT_DEV_ENABLED = import.meta.env.DEV || import.meta.env.VITE_AGENT_DEV === 'true';
const OPEN_AGENT_TAB = AGENT_DEV_ENABLED && /^\/agent-dev\/?$/.test(window.location.pathname);
if (OPEN_AGENT_TAB) {
  window.history.replaceState(window.history.state, '', '/' + window.location.search + window.location.hash);
}
const APP_BASE_PATH = detectAppBasePath(window.location.pathname);

const PRIMARY_AREAS: Array<{ id: AreaId; ko: string; ja: string }> = [
  { id: 'gangnam', ko: '강남', ja: '江南' },
  { id: 'hongdae', ko: '홍대', ja: '弘大' },
  { id: 'myeongdong', ko: '명동', ja: '明洞' },
  { id: 'sinchon', ko: '신촌', ja: '新村' }
];

const EXTRA_AREA_IDS: AreaId[] = [
  'jamsil',
  'seongsu',
  'yeouido',
  'magok',
  'nowon',
  'cheonho',
  'gwanak',
  'yongsan'
];

const EXTRA_SHORT: Record<string, { ko: string; ja: string }> = {
  jamsil: { ko: '잠실', ja: '蚕室' },
  seongsu: { ko: '성수 건대', ja: '聖水 建大' },
  yeouido: { ko: '여의도 영등포', ja: '汝矣島 永登浦' },
  magok: { ko: '마곡 김포', ja: '麻谷 金浦' },
  nowon: { ko: '노원 강북', ja: '盧原 江北' },
  cheonho: { ko: '천호 강동', ja: '千戸 江東' },
  gwanak: { ko: '신림 서울대', ja: '新林 ソウル大' },
  yongsan: { ko: '용산 공덕', ja: '龍山 孔徳' }
};

const VALID_AREAS: AreaId[] = [
  'all',
  'sinchon',
  'hongdae',
  'myeongdong',
  'yongsan',
  'gangnam',
  'jamsil',
  'seongsu',
  'yeouido',
  'magok',
  'nowon',
  'cheonho',
  'gwanak'
];

const VALID_SORTS: SortId[] = ['savings', 'rating', 'price', 'distance'];

function loadCachedUserLocation(): GeoPoint | null {
  try {
    const raw = sessionStorage.getItem(SESSION_LOC_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { lat?: unknown; lng?: unknown };
    if (
      typeof parsed.lat === 'number' &&
      typeof parsed.lng === 'number' &&
      Number.isFinite(parsed.lat) &&
      Number.isFinite(parsed.lng)
    ) {
      return { lat: parsed.lat, lng: parsed.lng };
    }
  } catch {
    // ignore
  }
  return null;
}

function saveCachedUserLocation(coords: GeoPoint): void {
  try {
    sessionStorage.setItem(SESSION_LOC_KEY, JSON.stringify(coords));
  } catch {
    // ignore
  }
}

function clearCachedUserLocation(): void {
  try {
    sessionStorage.removeItem(SESSION_LOC_KEY);
  } catch {
    // ignore
  }
}

function parseHomeQuery(search: string) {
  const params = new URLSearchParams(search);
  const langParam = params.get('lang');
  const menuParam = params.get('menu');
  const menuId = dataset.menus.find((m) => m.id === menuParam)?.id ?? dataset.menus[0].id;
  const areaParam = params.get('area');
  const area: AreaId = VALID_AREAS.includes(areaParam as AreaId) ? (areaParam as AreaId) : 'all';
  const sortParam = params.get('sort');
  const sort: SortId = VALID_SORTS.includes(sortParam as SortId) ? (sortParam as SortId) : 'savings';
  const traitParam = params.get('trait') ?? '';
  const traitFilters = normalizeTraitFilters(
    traitParam
      .split(',')
      .map((s) => s.trim() as TraitFilterId)
      .filter(Boolean)
  );
  const includeVat = params.get('vat') === '0' ? false : true;
  const searchQuery = params.get('q') ?? '';
  const japaneseOnly = params.get('jp') === '1';

  return {
    langParam,
    menuId,
    area,
    sort,
    traitFilters,
    includeVat,
    searchQuery,
    japaneseOnly
  };
}

function buildHomeUrl(params: {
  lang: Lang;
  menuId: string;
  area: AreaId;
  sort: SortId;
  traitFilters: TraitFilterId[];
  includeVat: boolean;
  japaneseOnly: boolean;
  searchQuery: string;
}): string {
  const url = new URL(APP_BASE_PATH, window.location.origin);
  const p = new URLSearchParams();
  p.set('lang', params.lang);
  p.set('menu', params.menuId);
  if (params.area !== 'all') p.set('area', params.area);
  if (params.sort !== 'savings') p.set('sort', params.sort);
  if (params.traitFilters.length > 0) p.set('trait', params.traitFilters.join(','));
  if (!params.includeVat) p.set('vat', '0');
  if (params.japaneseOnly) p.set('jp', '1');
  if (params.searchQuery.trim()) p.set('q', params.searchQuery.trim());
  url.search = p.toString();
  return url.toString();
}

function MisregWord({ word }: { word: string }) {
  return (
    <span className="misreg" data-text={word} aria-label={word}>
      {Array.from(word).map((ch, idx) => (
        <span className="dopa-char" aria-hidden="true" key={`${ch}-${idx}`}>
          {ch}
        </span>
      ))}
    </span>
  );
}

export function App() {
  const initialQuery = useMemo(() => parseHomeQuery(window.location.search), []);
  const initialRoute = useMemo(() => parseRoute(window.location.pathname, APP_BASE_PATH), []);
  const initialClinicParams = useMemo(() => new URLSearchParams(window.location.search), []);

  const [naverFx, setNaverFx] = useState<NaverFxSnapshot>(initialNaverFx);
  const [krwPer100Jpy, setKrwPer100Jpy] = useState<number>(
    initialNaverFx.krwPer100Jpy || dataset.meta.defaultKrwPer100Jpy
  );

  const [lang, setLang] = useState<Lang>(() => readSiteLanguage(initialQuery.langParam));
  const [menuId, setMenuId] = useState<string>(initialQuery.menuId);
  const [area, setArea] = useState<AreaId>(initialQuery.area);
  const [sort, setSort] = useState<SortId>(initialQuery.sort);
  const [traitFilters, setTraitFilters] = useState<TraitFilterId[]>(initialQuery.traitFilters);
  const [searchQuery, setSearchQuery] = useState<string>(initialQuery.searchQuery);
  const [japaneseOnly, setJapaneseOnly] = useState<boolean>(initialQuery.japaneseOnly);
  const [includeVat, setIncludeVat] = useState<boolean>(initialQuery.includeVat);
  const [filterOpen, setFilterOpen] = useState<boolean>(false);
  const [asideQr, setAsideQr] = useState<string | null>(null);

  const [detailPlaceId, setDetailPlaceId] = useState<string | null>(null);
  const [guideOpen, setGuideOpen] = useState<boolean>(false);
  const [shareOpen, setShareOpen] = useState<boolean>(false);
  const [shareLang, setShareLang] = useState<Lang>(lang);
  // AI 상담 대화. 다른 탭(시세표 안내 포함)에 다녀와도 남도록 App이 가진다.
  const agentChat = useAgentChat(lang, (turn) => {
    track('concierge_agent', {
      cards: turn.reply?.cards.length ?? 0,
      fallback: turn.reply ? (turn.reply.fallback ?? 'none') : turn.status
    });
  });
  const [activeTab, setActiveTab] = useState<'list' | 'info' | 'recommend' | 'saved'>(
    OPEN_AGENT_TAB ? 'recommend' : 'list'
  );
  const [infoMenuId, setInfoMenuId] = useState<string>(initialQuery.menuId);
  const lastMainTabRef = useRef<'list' | 'info' | 'recommend' | 'saved'>(OPEN_AGENT_TAB ? 'recommend' : 'list');
  const [savedClinicIds, setSavedClinicIds] = useState<string[]>(() => loadSavedClinicIds());
  const [savedClinicPlans, setSavedClinicPlans] = useState<Record<string, SavedClinicPlan>>(() =>
    loadSavedClinicPlans()
  );
  const [clinicFocusCalc, setClinicFocusCalc] = useState<boolean>(false);
  const [clinicOpenBooking, setClinicOpenBooking] = useState<boolean>(false);

  const [userLocation, setUserLocation] = useState<GeoPoint | null>(() => loadCachedUserLocation());
  const userLocationRef = useRef<GeoPoint | null>(userLocation);
  userLocationRef.current = userLocation;
  const [locatingUser, setLocatingUser] = useState<boolean>(false);
  const locatingRef = useRef(false);
  const pendingLocateToastRef = useRef(false);
  const gpsGrantedRef = useRef(false);
  const watchIdRef = useRef<number | null>(null);

  const [activeClinicId, setActiveClinicId] = useState<string | null>(() => {
    if (initialRoute.view === 'clinic' && initialRoute.clinicId) {
      return dataset.places.some((p) => p.id === initialRoute.clinicId)
        ? initialRoute.clinicId
        : null;
    }
    return null;
  });
  const [clinicSelectedMenus, setClinicSelectedMenus] = useState<string[]>(() => {
    const raw = initialClinicParams.get('menus');
    return raw ? raw.split(',').map((s) => s.trim()).filter(Boolean) : [initialQuery.menuId];
  });
  const [clinicVisits, setClinicVisits] = useState<number>(() => {
    const n = Number(initialClinicParams.get('v') ?? '1');
    return Number.isFinite(n) && n >= 1 ? Math.min(6, Math.round(n)) : 1;
  });


  const brandBtnRef = useRef<HTMLButtonElement>(null);
  const rankRef = useRef<HTMLElement>(null);

  const savedHomeScrollYRef = useRef<number>(0);

  const dopamineCtrl = useMemo(
    () => createBrandDopamineBurst(() => brandBtnRef.current),
    []
  );

  const showToast = useCallback(
    (
      message: string,
      isOk = false,
      action?: { label: string; onClick: () => void }
    ) => {
      const opts = action
        ? {
            action: {
              label: action.label,
              onClick: () => {
                triggerHaptic(6);
                action.onClick();
              }
            }
          }
        : undefined;
      if (isOk) {
        toast.success(message, opts);
      } else {
        toast(message, opts);
      }
    },
    []
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (!activeClinicId) dopamineCtrl.fireOnce();
    }, 220);
    return () => {
      window.clearTimeout(timer);
      dopamineCtrl.destroy();
    };
  }, [dopamineCtrl]);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.body.classList.toggle('is-clinic-view', Boolean(activeClinicId));
    if (activeClinicId) {
      const place = dataset.places.find((p) => p.id === activeClinicId);
      if (place) {
        document.title =
          lang === 'ja'
            ? `${place.nameJa} 料金・オーダーシート | ドパガキ美肌相場`
            : `${place.nameKo} 시세·오더시트 | 도파가키 피부시세`;
        return;
      }
    }
    document.title =
      lang === 'ja'
        ? `ドパガキ美肌相場 | ソウル美容皮膚科${TOTAL_CLINIC_COUNT}院 × 日本主要5院平均 3秒比較`
        : `도파가키 피부시세 | 서울 피부과 ${TOTAL_CLINIC_COUNT}곳 × 일본 5개 병원 평균 3초 비교`;
  }, [lang, activeClinicId]);

  const computeCurrentUrl = useCallback(
    (overrideLang?: Lang) => {
      const targetLang = overrideLang ?? lang;
      if (activeClinicId) {
        return buildClinicUrl(window.location.origin, APP_BASE_PATH, activeClinicId, {
          lang: targetLang,
          menuId,
          menus: clinicSelectedMenus,
          visits: clinicVisits,
          includeVat
        });
      }
      return buildHomeUrl({
        lang: targetLang,
        menuId,
        area,
        sort,
        traitFilters,
        includeVat,
        japaneseOnly,
        searchQuery
      });
    },
    [
      lang,
      activeClinicId,
      menuId,
      clinicSelectedMenus,
      clinicVisits,
      includeVat,
      area,
      sort,
      traitFilters,
      japaneseOnly,
      searchQuery
    ]
  );

  useEffect(() => {
    try {
      const nextUrl = computeCurrentUrl();
      window.history.replaceState(
        activeClinicId ? { view: 'clinic', clinicId: activeClinicId } : { view: 'home' },
        '',
        nextUrl
      );
    } catch {
      // ignore history restrictions
    }
  }, [computeCurrentUrl, activeClinicId]);

  const startLocationWatch = useCallback(() => {
    if (
      watchIdRef.current !== null ||
      !('geolocation' in navigator) ||
      typeof navigator.geolocation.watchPosition !== 'function'
    ) {
      return;
    }
    watchIdRef.current = navigator.geolocation.watchPosition(
      (pos) => {
        const coords: GeoPoint = {
          lat: pos.coords.latitude,
          lng: pos.coords.longitude
        };
        gpsGrantedRef.current = true;
        if (hasMeaningfulLocationChange(userLocationRef.current, coords)) {
          userLocationRef.current = coords;
          setUserLocation(coords);
          saveCachedUserLocation(coords);
        }
      },
      () => {
        // Keep last valid fix on transient watch errors; explicit taps still re-fetch.
      },
      {
        enableHighAccuracy: true,
        timeout: 15000,
        maximumAge: 10000
      }
    );
  }, []);

  const requestUserLocation = useCallback(
    (options: { silent?: boolean; fresh?: boolean } = {}) => {
      const { silent = false, fresh = false } = options;
      if (locatingRef.current) {
        if (!silent) pendingLocateToastRef.current = true;
        return;
      }
      const copy = getCopy(lang);
      if (!('geolocation' in navigator)) {
        if (!silent) showToast(copy.toastLocateUnsupported);
        return;
      }

      locatingRef.current = true;
      pendingLocateToastRef.current = !silent;
      setLocatingUser(true);

      navigator.geolocation.getCurrentPosition(
        (pos) => {
          const coords = {
            lat: pos.coords.latitude,
            lng: pos.coords.longitude
          };
          const shouldToast = pendingLocateToastRef.current;
          locatingRef.current = false;
          pendingLocateToastRef.current = false;
          setLocatingUser(false);
          gpsGrantedRef.current = true;
          startLocationWatch();

          if (shouldToast || hasMeaningfulLocationChange(userLocationRef.current, coords)) {
            userLocationRef.current = coords;
            setUserLocation(coords);
            saveCachedUserLocation(coords);
          }

          const inKorea = isPointInSouthKorea(coords);
          if (shouldToast) {
            const liveCopy = getCopy(lang);
            if (!inKorea) {
              showToast(
                lang === 'ja'
                  ? '現在海外にいるため距離を非表示にしています（韓国到着後に表示）'
                  : '현재 해외 위치라 거리를 숨겼어요 (한국 도착 후 자동 표시)'
              );
              return;
            }
            const allFromUser = buildRankedRows(
              dataset,
              menuId,
              'all',
              'distance',
              krwPer100Jpy,
              includeVat,
              { origin: coords }
            );
            const closest = allFromUser[0];
            if (closest && closest.distanceMeters <= 30000) {
              const clinicName = lang === 'ja' ? closest.place.nameJa : closest.place.nameKo;
              const distText =
                closest.distanceMeters < 1000
                  ? `${closest.distanceMeters}m`
                  : `${(closest.distanceMeters / 1000).toFixed(1)}km`;
              showToast(liveCopy.toastLocateMoved(clinicName, distText), true);
            } else {
              showToast(liveCopy.toastLocateOutsideSeoul, true);
            }
          }
        },
        (err) => {
          const shouldToast = pendingLocateToastRef.current;
          locatingRef.current = false;
          pendingLocateToastRef.current = false;
          setLocatingUser(false);
          if (err.code === err.PERMISSION_DENIED) {
            gpsGrantedRef.current = false;
            if (
              watchIdRef.current !== null &&
              'geolocation' in navigator &&
              typeof navigator.geolocation.clearWatch === 'function'
            ) {
              navigator.geolocation.clearWatch(watchIdRef.current);
              watchIdRef.current = null;
            }
            userLocationRef.current = null;
            setUserLocation(null);
            clearCachedUserLocation();
          }
          if (shouldToast) {
            const liveCopy = getCopy(lang);
            if (err.code === err.PERMISSION_DENIED) {
              showToast(liveCopy.toastLocateDenied);
            } else {
              showToast(liveCopy.toastLocateError);
            }
          }
        },
        {
          enableHighAccuracy: true,
          timeout: 10000,
          maximumAge: fresh ? 0 : 15000
        }
      );
    },
    [lang, menuId, krwPer100Jpy, includeVat, showToast, startLocationWatch]
  );

  useEffect(() => {
    let cancelled = false;
    const fxUrl = new URL(`${APP_BASE_PATH}naver-fx.json`, window.location.origin);
    fxUrl.searchParams.set('v', String(Date.now()));
    void fetch(fxUrl.toString(), { cache: 'no-store' })
      .then((res) => (res.ok ? res.json() : null))
      .then((fresh: Partial<NaverFxSnapshot> | null) => {
        if (
          cancelled ||
          !fresh ||
          typeof fresh.krwPer100Jpy !== 'number' ||
          !Number.isFinite(fresh.krwPer100Jpy) ||
          fresh.krwPer100Jpy < 600 ||
          fresh.krwPer100Jpy > 1500
        ) {
          return;
        }
        setNaverFx((prev) => ({ ...prev, ...fresh }));
        setKrwPer100Jpy(fresh.krwPer100Jpy);
      })
      .catch(() => {
        // Keep bundled Naver FX snapshot
      });

    // sessionStorage 캐시가 있어도 진입 시 항상 최신 GPS 좌표를 백그라운드로 갱신한다.
    if ('geolocation' in navigator) {
      requestUserLocation({ silent: true, fresh: true });
    }
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (
        document.visibilityState === 'visible' &&
        'geolocation' in navigator &&
        (gpsGrantedRef.current || userLocationRef.current)
      ) {
        requestUserLocation({ silent: true, fresh: true });
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [requestUserLocation]);

  useEffect(() => {
    return () => {
      if (
        watchIdRef.current !== null &&
        'geolocation' in navigator &&
        typeof navigator.geolocation.clearWatch === 'function'
      ) {
        navigator.geolocation.clearWatch(watchIdRef.current);
        watchIdRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const onPopState = () => {
      setFilterOpen(false);
      setGuideOpen(false);
      setShareOpen(false);
      setDetailPlaceId(null);

      const parsed = parseHomeQuery(window.location.search);
      if (parsed.langParam === 'ja' || parsed.langParam === 'ko') {
        setLang(parsed.langParam);
      }
      setMenuId(parsed.menuId);
      setArea(parsed.area);
      setSort(parsed.sort);
      setTraitFilters(parsed.traitFilters);
      setIncludeVat(parsed.includeVat);
      setSearchQuery(parsed.searchQuery);
      setJapaneseOnly(parsed.japaneseOnly);

      const route = parseRoute(window.location.pathname, APP_BASE_PATH);
      if (route.view === 'clinic' && route.clinicId) {
        const sp = new URLSearchParams(window.location.search);
        const menusParam = sp.get('menus');
        const menus = menusParam
          ? menusParam.split(',').map((s) => s.trim()).filter(Boolean)
          : [parsed.menuId];
        const vParam = Number(sp.get('v') ?? '1');
        setClinicSelectedMenus(menus);
        setClinicVisits(Number.isFinite(vParam) && vParam >= 1 ? Math.min(6, Math.round(vParam)) : 1);
        setActiveClinicId(route.clinicId);
      } else {
        setActiveClinicId(null);
      }
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  // Desktop side panel: always generate a fixed QR pointing to the Ranking tab's Rejuran 2cc view,
  // regardless of active tab, selected treatment, clinic detail, or initial viewport width.
  useEffect(() => {
    let cancelled = false;
    const fixedHomeUrl = buildAsideRejuranQrUrl(window.location.origin, APP_BASE_PATH, lang);
    void QRCode.toDataURL(fixedHomeUrl, {
      margin: 1,
      width: 240,
      color: { dark: '#1f2a6b', light: '#ffffff' }
    }).then((url) => {
      if (!cancelled) setAsideQr(url);
    });
    return () => {
      cancelled = true;
    };
  }, [lang]);

  // Expose the masthead height so the quick bar can stick right under it.
  useEffect(() => {
    const head = document.getElementById('sitehead');
    if (!head) return;
    const sync = () =>
      document.documentElement.style.setProperty('--sitehead-h', `${head.offsetHeight}px`);
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(head);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (detailPlaceId) {
        setDetailPlaceId(null);
      } else if (guideOpen) {
        setGuideOpen(false);
        setActiveTab(lastMainTabRef.current);
      } else if (shareOpen) {
        setShareOpen(false);
        setActiveTab(lastMainTabRef.current);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [detailPlaceId, guideOpen, shareOpen]);

  const navigateToClinic = (
    placeId: string,
    pushHistory: boolean,
    initialMenus?: string[],
    initialVisits = 1,
    options?: { focusCalc?: boolean; openBooking?: boolean }
  ) => {
    const place = dataset.places.find((p) => p.id === placeId);
    if (!place) return;
    if (!activeClinicId) {
      savedHomeScrollYRef.current = window.scrollY;
    }
    setDetailPlaceId(null);
    setGuideOpen(false);
    setShareOpen(false);

    const offeredIds = dataset.menus.filter((m) => Boolean(place.prices[m.id])).map((m) => m.id);
    const validInit = (initialMenus ?? []).filter((id) => offeredIds.includes(id));
    const fallbackMenu = offeredIds.includes(menuId) ? menuId : offeredIds[0];
    const nextMenus = validInit.length > 0 ? validInit : fallbackMenu ? [fallbackMenu] : [];
    const nextVisits = Math.max(1, Math.min(6, initialVisits));

    setClinicSelectedMenus(nextMenus);
    setClinicVisits(nextVisits);
    setClinicFocusCalc(Boolean(options?.focusCalc));
    setClinicOpenBooking(Boolean(options?.openBooking));
    setActiveClinicId(place.id);

    if (pushHistory) {
      try {
        const nextUrl = buildClinicUrl(window.location.origin, APP_BASE_PATH, place.id, {
          lang,
          menuId,
          menus: nextMenus,
          visits: nextVisits,
          includeVat
        });
        window.history.pushState({ view: 'clinic', clinicId: place.id }, '', nextUrl);
      } catch {
        // ignore
      }
    }
    if (!options?.focusCalc) {
      window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior });
    }
  };

  const navigateToHome = (pushHistory: boolean, targetScroll?: 'list') => {
    setActiveClinicId(null);
    setClinicFocusCalc(false);
    setClinicOpenBooking(false);
    if (pushHistory) {
      try {
        const nextUrl = buildHomeUrl({
          lang,
          menuId,
          area,
          sort,
          traitFilters,
          includeVat,
          japaneseOnly,
          searchQuery
        });
        window.history.pushState({ view: 'home' }, '', nextUrl);
      } catch {
        // ignore
      }
    }
    requestAnimationFrame(() => {
      if (targetScroll === 'list') {
        rankRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      } else {
        window.scrollTo({ top: savedHomeScrollYRef.current, behavior: 'instant' as ScrollBehavior });
      }
    });
  };

  const switchLanguage = (nextLang: Lang) => {
    if (lang === nextLang) return;
    triggerHaptic(6);
    setLang(nextLang);
    setShareLang(nextLang);
    saveSiteLanguage(nextLang);
  };

  const goToDefaultHome = () => {
    triggerHaptic(6);
    setDetailPlaceId(null);
    setGuideOpen(false);
    setShareOpen(false);

    const wasClinic = Boolean(activeClinicId);
    const defaultMenu = dataset.menus[0].id;
    setMenuId(defaultMenu);
    setArea('all');
    setSort('savings');
    setTraitFilters([]);
    setSearchQuery('');
    setJapaneseOnly(false);
    savedHomeScrollYRef.current = 0;
    setInfoMenuId(defaultMenu);
    lastMainTabRef.current = 'list';
    setActiveTab('list');

    if (wasClinic) {
      setActiveClinicId(null);
      try {
        const nextUrl = buildHomeUrl({
          lang,
          menuId: defaultMenu,
          area: 'all',
          sort: 'savings',
          traitFilters: [],
          includeVat,
          japaneseOnly: false,
          searchQuery: ''
        });
        window.history.pushState({ view: 'home' }, '', nextUrl);
      } catch {
        // ignore
      }
    } else {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  };

  const copy = getCopy(lang);
  const isJa = lang === 'ja';
  const activeMenu = dataset.menus.find((m) => m.id === menuId) ?? dataset.menus[0];
  const bank = isJa ? naverFx.bankJa : naverFx.bankKo;

  const allInMenu = useMemo(
    () =>
      buildRankedRows(dataset, menuId, 'all', sort, krwPer100Jpy, includeVat, {
        searchQuery,
        japaneseOnly,
        origin: userLocation,
        placeFilter:
          traitFilters.length === 0 ? undefined : (place) => matchesTraitFilters(place, traitFilters)
      }),
    [menuId, sort, krwPer100Jpy, includeVat, searchQuery, japaneseOnly, userLocation, traitFilters]
  );

  const countByArea = useMemo(() => {
    const map = new Map<string, number>();
    for (const r of allInMenu) {
      map.set(r.place.area, (map.get(r.place.area) ?? 0) + 1);
    }
    return map;
  }, [allInMenu]);

  const rowsBeforeJpFilter = useMemo(() => {
    // Reuse `allInMenu` in the common unfiltered default case instead of recomputing all 137 clinics twice.
    if (area === 'all' && !japaneseOnly && traitFilters.length === 0) {
      return allInMenu;
    }
    return buildRankedRows(dataset, menuId, area, sort, krwPer100Jpy, includeVat, {
      searchQuery,
      japaneseOnly: false,
      origin: userLocation
    });
  }, [allInMenu, menuId, area, sort, krwPer100Jpy, includeVat, searchQuery, japaneseOnly, traitFilters.length, userLocation]);

  const baseRowsForTraits = useMemo(
    () => (japaneseOnly ? rowsBeforeJpFilter.filter((r) => r.place.japaneseSupport) : rowsBeforeJpFilter),
    [rowsBeforeJpFilter, japaneseOnly]
  );

  const jpAvailableCount = useMemo(
    () =>
      (traitFilters.length === 0
        ? rowsBeforeJpFilter
        : rowsBeforeJpFilter.filter((r) => matchesTraitFilters(r.place, traitFilters))
      ).filter((r) => r.place.japaneseSupport).length,
    [rowsBeforeJpFilter, traitFilters]
  );

  const currentRows: ComputedRow[] = useMemo(
    () =>
      traitFilters.length === 0
        ? baseRowsForTraits
        : baseRowsForTraits.filter((r) => matchesTraitFilters(r.place, traitFilters)),
    [baseRowsForTraits, traitFilters]
  );

  const inKoreaLoc = isPointInSouthKorea(userLocation);

  const activeClinicPlace = useMemo(
    () => (activeClinicId ? dataset.places.find((p) => p.id === activeClinicId) ?? null : null),
    [activeClinicId]
  );

  const detailRow = useMemo(() => {
    if (!detailPlaceId) return null;
    return currentRows.find((r) => r.place.id === detailPlaceId) ?? null;
  }, [detailPlaceId, currentRows]);

  const activeFilterCount = countActiveFilters({
    area,
    japaneseOnly,
    traitCount: traitFilters.length,
    searchQuery
  });

  const areaChips: FilterChip[] = useMemo(
    () => [
      { id: 'all', label: isJa ? '全体' : '전체', count: allInMenu.length, pressed: area === 'all' },
      ...[...PRIMARY_AREAS.map((a) => a.id), ...EXTRA_AREA_IDS].map((id) => {
        const primary = PRIMARY_AREAS.find((a) => a.id === id);
        const label = primary ? (isJa ? primary.ja : primary.ko) : isJa ? EXTRA_SHORT[id].ja : EXTRA_SHORT[id].ko;
        return { id, label, count: countByArea.get(id) ?? 0, pressed: area === id };
      })
    ],
    [isJa, allInMenu.length, area, countByArea]
  );

  const traitChips: FilterChip[] = useMemo(
    () =>
      TRAIT_FILTERS.map((tf) => {
        const isAll = tf.id === 'all';
        const pressed = isAll ? traitFilters.length === 0 : traitFilters.includes(tf.id);
        const count = isAll
          ? baseRowsForTraits.length
          : baseRowsForTraits.filter((r) =>
              matchesTraitFilters(r.place, pressed ? traitFilters : [...traitFilters, tf.id])
            ).length;
        return {
          id: tf.id,
          label: isJa ? tf.labelJa : tf.labelKo,
          count,
          pressed,
          disabled: !isAll && count === 0 && !pressed,
          icon: tf.icon
        };
      }),
    [isJa, traitFilters, baseRowsForTraits]
  );

  const handleLightHaptic = useCallback(() => triggerHaptic(6), []);
  const navigateToClinicRef = useRef(navigateToClinic);
  navigateToClinicRef.current = navigateToClinic;
  const handleOpenHomeClinic = useCallback(
    (placeId: string) => {
      track('detail_open', { place_id: placeId, menu: menuId, lang });
      navigateToClinicRef.current(placeId, true, [menuId], 1);
    },
    [menuId, lang]
  );

  const resetFilters = () => {
    const prev = { area, traitFilters: [...traitFilters], searchQuery, japaneseOnly };
    const hadAny =
      prev.area !== 'all' ||
      prev.traitFilters.length > 0 ||
      prev.searchQuery.trim() !== '' ||
      prev.japaneseOnly;
    setArea('all');
    setTraitFilters([]);
    setSearchQuery('');
    setJapaneseOnly(false);
    if (hadAny) {
      showToast(
        isJa ? 'フィルターをリセットしました' : '필터를 초기화했어요',
        false,
        {
          label: isJa ? '元に戻す' : '되돌리기',
          onClick: () => {
            setArea(prev.area);
            setTraitFilters(prev.traitFilters);
            setSearchQuery(prev.searchQuery);
            setJapaneseOnly(prev.japaneseOnly);
          }
        }
      );
    }
  };

  return (
    <MotionConfig reducedMotion="user" transition={{ ease: [0.23, 1, 0.32, 1], duration: 0.22 }}>
      <div className="app-shell">
      <aside className="app-aside" aria-label={isJa ? 'ドパガキについて' : '도파가키 소개'}>
        <div className="app-aside-card">
          <div className="app-aside-stage">
            <div className="app-aside-meta">
              <span className="app-aside-tag">SEOUL × TOKYO</span>
            </div>

            <div className="app-aside-hero">
              <div className="app-aside-portrait">
                <img
                  src={dopagakiMarkUrl}
                  alt={isJa ? 'ドパガキキャラクター' : '도파가키 캐릭터'}
                  width={92}
                  height={92}
                />
                <svg
                  className="app-aside-spark is-lg"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <path d="M12 1.5L14.4 9.6L22.5 12L14.4 14.4L12 22.5L9.6 14.4L1.5 12L9.6 9.6Z" />
                </svg>
                <svg
                  className="app-aside-spark is-sm"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <path d="M12 1.5L14.4 9.6L22.5 12L14.4 14.4L12 22.5L9.6 14.4L1.5 12L9.6 9.6Z" />
                </svg>
              </div>

              <div className="app-aside-wordmark">
                <span className="app-aside-kicker">
                  {isJa ? '価格を見てドーパミン爆発！' : '가격 보고 도파민 터지는'}
                </span>
                <p className="app-aside-brand">{isJa ? 'ドパガキ' : '도파가키'}</p>
                <span className="app-aside-subbrand">
                  {isJa ? '美肌相場ガイド' : '피부시세 가이드'}
                </span>
              </div>
            </div>
          </div>

          <div className="app-aside-body">
            <p className="app-aside-lead">
              {isJa ? (
                <>
                  ソウルの美容皮膚科、
                  <br />
                  日本より<em>いくら安い？</em>
                </>
              ) : (
                <>
                  서울 피부과,
                  <br />
                  일본보다 <em>얼마나 쌀까?</em>
                </>
              )}
            </p>

            <div className="app-aside-stats">
              <div className="app-aside-stat">
                <strong className="num">{isJa ? `${TOTAL_CLINIC_COUNT}院` : `${TOTAL_CLINIC_COUNT}곳`}</strong>
                <span>{isJa ? 'ソウル検証院' : '서울 검증 병원'}</span>
              </div>
              <div className="app-aside-stat">
                <strong className="num">{isJa ? '日本5院' : '일본 5곳'}</strong>
                <span>{isJa ? '平均と3秒比較' : '평균가 3초 비교'}</span>
              </div>
              <div className="app-aside-stat">
                <strong>{isJa ? '公式証拠' : '공식 캡처'}</strong>
                <span>{isJa ? '税込10%反映' : '부가세 10% 반영'}</span>
              </div>
            </div>
          </div>
        </div>
        {asideQr && (
          <div className="app-aside-qr">
            <div className="app-aside-qr-copy">
              <span className="app-aside-qr-tag">MOBILE</span>
              <p className="app-aside-qr-title">
                <Smartphone size={15} strokeWidth={2.2} />
                <span>{isJa ? 'スマホで開く' : '휴대폰으로 열기'}</span>
              </p>
              <p className="app-aside-qr-sub">
                {isJa ? 'カメラでQRを読み取ってください' : '카메라로 QR을 스캔하세요'}
              </p>
            </div>
            <div className="app-aside-qr-frame">
              <img
                src={asideQr}
                alt={isJa ? 'ランキング（リジュラン2cc）QRコード' : '순위(리쥬란 2cc) QR 코드'}
                width={104}
                height={104}
              />
            </div>
          </div>
        )}
      </aside>
      <div className="app-col">
      <header className="sitehead" id="sitehead">
        <div className="shrow">
          <button
            ref={brandBtnRef}
            type="button"
            className="shleft shleft-btn"
            id="brand-home-btn"
            onClick={() => {
              goToDefaultHome();
              dopamineCtrl.fire();
            }}
          >
            <img
              className="brand-emblem"
              src={dopagakiMarkUrl}
              width={48}
              height={48}
              alt=""
              fetchPriority="high"
            />
            <div className="brand-stack">
              <span className="logo-word" id="brand-word" data-lang={lang}>
                <MisregWord word={isJa ? 'ドパガキ' : '도파가키'} />{' '}
                <span className="logo-sub">{isJa ? '美肌相場' : '피부시세'}</span>
              </span>
              <span className="brand-meta" id="brand-meta">
                {isJa
                  ? `ソウル${TOTAL_BRAND_COUNT}ブランド ${TOTAL_CLINIC_COUNT}院 公式料金`
                  : `서울 ${TOTAL_BRAND_COUNT}개 브랜드 ${TOTAL_CLINIC_COUNT}곳 공식가`}
              </span>
            </div>
          </button>

          <div className="shright">
            <button
              type="button"
              className="sh-btn"
              id="head-share-btn"
              aria-label={copy.shareBtn}
              title={copy.shareBtn}
              onClick={() => {
                triggerHaptic(6);
                setShareLang(lang);
                setShareOpen(true);
              }}
            >
              <Share2 size={15} strokeWidth={2.2} />
              <span id="head-share-label">{copy.shareBtn}</span>
            </button>

            <div className="lang-switch has-mp-bg" id="head-lang-switch" role="group" aria-label="Language">
              <AnimatedBackground
                value={lang}
                onValueChange={(nextId) => {
                  if (nextId === 'ja' || nextId === 'ko') {
                    switchLanguage(nextId);
                  }
                }}
                className="mp-ink-pill"
                transition={{ type: 'spring', bounce: 0, duration: 0.2 }}
              >
                <button
                  type="button"
                  data-id="ja"
                  className="lang-btn"
                  data-lang="ja"
                  aria-pressed={lang === 'ja'}
                >
                  日本語
                </button>
                <button
                  type="button"
                  data-id="ko"
                  className="lang-btn"
                  data-lang="ko"
                  aria-pressed={lang === 'ko'}
                >
                  한국어
                </button>
              </AnimatedBackground>
            </div>
          </div>
        </div>
      </header>

      <main className="screen" id="screen">
        {activeClinicPlace ? (
          <div className="clinic-view" id="clinic-view">
            <ClinicPageView
              place={activeClinicPlace}
              dataset={dataset}
              naverFx={naverFx}
              lang={lang}
              includeVat={includeVat}
              krwPer100Jpy={krwPer100Jpy}
              selectedMenus={clinicSelectedMenus}
              visits={clinicVisits}
              userLocation={userLocation}
              locatingUser={locatingUser}
              onChangeSelectedMenus={setClinicSelectedMenus}
              onChangeVisits={setClinicVisits}
              onToggleVat={(next) => setIncludeVat(next)}
              onBack={() => navigateToHome(true)}
              onSelectClinic={(cid) => navigateToClinic(cid, true)}
              onOpenShare={() => {
                setShareLang(lang);
                setShareOpen(true);
              }}
              onShowToast={showToast}
              onSavedIdsChange={setSavedClinicIds}
              onSavedStateChange={(ids, plans) => {
                setSavedClinicIds(ids);
                setSavedClinicPlans(plans);
              }}
              savedPlan={savedClinicPlans[activeClinicPlace.id] ?? null}
              backTo={lastMainTabRef.current}
              focusBundleEditor={clinicFocusCalc}
              openBookingSheet={clinicOpenBooking}
              onRequestLocation={() => requestUserLocation({ silent: false, fresh: true })}
            />
          </div>
        ) : activeTab === 'info' ? (
          <TreatmentInfoView
            dataset={dataset}
            lang={lang}
            selectedMenuId={infoMenuId}
            onSelectMenu={(nextId) => setInfoMenuId(nextId)}
            onHaptic={() => triggerHaptic(6)}
          />
        ) : activeTab === 'recommend' ? (
          <AgentConsultView
            lang={lang}
            chat={agentChat}
            savedIds={savedClinicIds}
            onToggleSaveClinic={(pid, bundleMenuIds) => {
              triggerHaptic(8);
              const res = toggleSavedClinicId(pid, { menuIds: bundleMenuIds, visits: 1 });
              setSavedClinicIds(res.ids);
              setSavedClinicPlans(res.plans);
              const target = dataset.places.find((p) => p.id === pid);
              const pName = target ? (isJa ? target.nameJa : target.nameKo) : '';
              const multiCount = (bundleMenuIds?.length ?? 0) >= 2 ? bundleMenuIds!.length : 0;
              showToast(
                isJa
                  ? res.saved
                    ? pName
                      ? multiCount
                        ? `${pName}（${multiCount}施術セット）を保存しました`
                        : `${pName}を保存しました`
                      : 'このクリニックを保存しました'
                    : pName
                      ? `${pName}の保存を解除しました`
                      : '保存を解除しました'
                  : res.saved
                    ? pName
                      ? multiCount
                        ? `${pName} (${multiCount}개 묶음) 저장했어요`
                        : `${pName} 저장했어요`
                      : '이 병원을 저장했어요'
                    : pName
                      ? `${pName} 저장을 해제했어요`
                      : '저장을 해제했어요',
                res.saved,
                {
                  label: isJa ? '元に戻す' : '되돌리기',
                  onClick: () => {
                    if (res.saved) {
                      const reverted = removeSavedClinic(pid);
                      setSavedClinicIds(reverted.ids);
                      setSavedClinicPlans(reverted.plans);
                    } else {
                      const restored = saveClinicPlan(
                        pid,
                        res.previousPlan?.menuIds ?? bundleMenuIds ?? [],
                        res.previousPlan?.visits ?? 1
                      );
                      setSavedClinicIds(restored.ids);
                      setSavedClinicPlans(restored.plans);
                    }
                  }
                }
              );
            }}
            onOpenClinic={(pid, menus, options) => {
              triggerHaptic(10);
              if (menus[0]) setMenuId(menus[0]);
              navigateToClinic(pid, true, menus, 1, { openBooking: options?.booking });
            }}
            onOpenPriceTable={() => {
              triggerHaptic(10);
              lastMainTabRef.current = 'list';
              setActiveTab('list');
              window.scrollTo({ top: 0, behavior: 'smooth' });
            }}
            onHaptic={() => triggerHaptic(6)}
          />
        ) : activeTab === 'saved' ? (
          <SavedClinicsView
            lang={lang}
            dataset={dataset}
            savedIds={savedClinicIds}
            savedPlans={savedClinicPlans}
            defaultMenuId={menuId}
            krwPer100Jpy={krwPer100Jpy}
            includeVat={includeVat}
            userLocation={userLocation}
            onOpenClinic={(pid, targetMenuIds, targetVisits = 1, focusBundleEditor = false) => {
              triggerHaptic(8);
              navigateToClinic(pid, true, targetMenuIds, targetVisits, {
                focusCalc: focusBundleEditor
              });
            }}
            onRemoveClinic={(place) => {
              const res = removeSavedClinic(place.id);
              setSavedClinicIds(res.ids);
              setSavedClinicPlans(res.plans);
              const pName = isJa ? place.nameJa : place.nameKo;
              showToast(
                isJa ? `${pName}の保存を解除しました` : `${pName} 저장을 해제했어요`,
                false,
                {
                  label: isJa ? '元に戻す' : '되돌리기',
                  onClick: () => {
                    const restored = saveClinicPlan(
                      place.id,
                      res.previousPlan?.menuIds ?? [],
                      res.previousPlan?.visits ?? 1
                    );
                    setSavedClinicIds(restored.ids);
                    setSavedClinicPlans(restored.plans);
                  }
                }
              );
            }}
            onClearAll={() => {
              const prevIds = [...savedClinicIds];
              const prevPlans = { ...savedClinicPlans };
              if (prevIds.length === 0) return;
              const cleared = restoreSavedClinics([], {});
              setSavedClinicIds(cleared.ids);
              setSavedClinicPlans(cleared.plans);
              showToast(
                isJa ? '保存リストを空にしました' : '저장 목록을 모두 비웠어요',
                false,
                {
                  label: isJa ? '元に戻す' : '되돌리기',
                  onClick: () => {
                    const restored = restoreSavedClinics(prevIds, prevPlans);
                    setSavedClinicIds(restored.ids);
                    setSavedClinicPlans(restored.plans);
                  }
                }
              );
            }}
            onGoRanking={() => {
              lastMainTabRef.current = 'list';
              setActiveTab('list');
              window.scrollTo({ top: 0, behavior: 'smooth' });
            }}
            onGoRecommend={() => {
              lastMainTabRef.current = 'recommend';
              setActiveTab('recommend');
              window.scrollTo({ top: 0, behavior: 'smooth' });
            }}
            onHaptic={() => triggerHaptic(6)}
          />
        ) : (
          <div className="home-view" id="home-view">
            <section className="quickbar" id="controls" aria-label={isJa ? '施術と絞り込み' : '시술과 필터'}>
                <div className="treat-grid treat-row" id="treat-grid" role="group" aria-label="Treatment">
                  {dataset.menus.map((m) => {
                    const picker = getMenuPickerLabel(m, isJa);
                    return (
                      <button
                        key={m.id}
                        type="button"
                        data-id={m.id}
                        className="treat-cell"
                        data-menu={m.id}
                        aria-pressed={m.id === activeMenu.id}
                        onClick={() => {
                          if (m.id !== menuId) {
                            triggerHaptic(6);
                            setMenuId(m.id);
                          }
                        }}
                      >
                        <MenuEmoji menuId={m.id} size={16} className="treat-emoji" />
                        <span className="treat-label">
                          {picker.main}
                          {picker.alias && <span className="treat-alias">{picker.alias}</span>}
                        </span>
                      </button>
                    );
                  })}
                </div>
                <div className="quick-tools">
                    <div className="sorts has-mp-bg" id="sorts-switch" role="group" aria-label="Sort">
                      <AnimatedBackground
                        value={sort === 'price' ? 'savings' : sort}
                        onValueChange={(nextSort) => {
                          if (nextSort !== 'savings' && nextSort !== 'rating' && nextSort !== 'distance') {
                            return;
                          }
                          if (sort !== nextSort) {
                            triggerHaptic(6);
                            setSort(nextSort);
                          }
                          if (nextSort === 'distance') {
                            if (sort === 'distance') {
                              triggerHaptic(6);
                            }
                            requestUserLocation({ silent: false, fresh: true });
                          }
                        }}
                        className="mp-ink-pill"
                        transition={{ type: 'spring', bounce: 0, duration: 0.2 }}
                      >
                        <button
                          type="button"
                          data-id="savings"
                          className="sort-btn"
                          data-sort="savings"
                          aria-pressed={sort !== 'distance' && sort !== 'rating'}
                        >
                          {isJa ? 'おトク順' : '절약순'}
                        </button>
                        <button
                          type="button"
                          data-id="rating"
                          className="sort-btn"
                          data-sort="rating"
                          aria-pressed={sort === 'rating'}
                        >
                          {isJa ? 'AI評価順' : 'AI평점순'}
                        </button>
                        <button
                          type="button"
                          data-id="distance"
                          className="sort-btn"
                          data-sort="distance"
                          aria-pressed={sort === 'distance'}
                        >
                          {isJa ? '近い順' : '거리순'}
                        </button>
                      </AnimatedBackground>
                    </div>
                  <button
                    type="button"
                    className="filter-btn"
                    id="open-filter-btn"
                    aria-haspopup="dialog"
                    onClick={() => {
                      triggerHaptic(6);
                      track('filter_open', { lang, menu: menuId });
                      setFilterOpen(true);
                    }}
                  >
                    <SvgIcon name="sliders" />
                    <span>{isJa ? '絞り込み' : '필터'}</span>
                    {activeFilterCount > 0 && (
                      <span className="filter-badge num">{activeFilterCount}</span>
                    )}
                  </button>
                </div>
              </section>

            <section
              className="rank"
              id="rank"
              ref={rankRef}
              aria-label="Clinic Price Ledger"
            >
              <div id="rows-container">
                {currentRows.length === 0 ? (
                  <div className="empty-state">
                    <h3>{copy.emptyListTitle}</h3>
                    <p>{copy.emptyListBody}</p>
                    <button
                      type="button"
                      className="reset-btn"
                      id="reset-filters-btn"
                      onClick={() => {
                        triggerHaptic(6);
                        setArea('all');
                        setTraitFilters([]);
                        setSearchQuery('');
                        setJapaneseOnly(false);
                      }}
                    >
                      {copy.resetAreaBtn}
                    </button>
                  </div>
                ) : (
                  <BrandGroupList
                    rows={currentRows}
                    sort={sort}
                    lang={lang}
                    inKoreaLoc={inKoreaLoc}
                    jpSupportLabel={copy.jpSupportTag}
                    onHaptic={handleLightHaptic}
                    onOpenClinic={handleOpenHomeClinic}
                  />
                )}
              </div>
            </section>
          </div>
        )}
      </main>

      <footer className="sitefoot" id="sitefoot">
        <div className="sitefoot-inner">
          <nav className="sitefoot-nav" aria-label="Footer">
            <button
              type="button"
              className="sitefoot-link"
              onClick={() => {
                triggerHaptic(6);
                setGuideOpen(true);
              }}
            >
              {isJa ? '2026 豆知識' : '2026 꿀팁'}
            </button>
            <button
              type="button"
              className="sitefoot-link"
              onClick={() => {
                triggerHaptic(6);
                setShareLang(lang);
                setShareOpen(true);
              }}
            >
              {isJa ? '共有 QR' : '공유 QR'}
            </button>
            <a
              className="sitefoot-link"
              href={naverFx.sourceUrl}
              target="_blank"
              rel="noopener noreferrer"
            >
              {isJa ? 'NAVER為替' : '네이버 환율'}
            </a>
            <button
              type="button"
              className="sitefoot-link"
              onClick={() => switchLanguage(lang === 'ja' ? 'ko' : 'ja')}
            >
              {isJa ? '한국어版' : '日本語版'}
            </button>
          </nav>
          <ul>
            {(isJa
              ? [
                  `ソウル主要${TOTAL_BRAND_COUNT}ブランド${TOTAL_CLINIC_COUNT}院の美容皮膚科公式サイト公開価格のみを集めています。`,
                  '日本側の比較基準は主要5院の税込公式料金の平均値（上部の日本5院平均相場カードから内訳を確認可）です。',
                  `円換算はNAVER金融（${bank} ${naverFx.dateLabel} 売買基準レート 100円=₩${naverFx.krwPer100Jpy.toFixed(2).replace(/\.?0+$/, '')}）を毎日自動反映し、2026年免税終了後の韓国税金10%を加算比較しています。`
                ]
              : [
                  `공식 홈페이지에 가격표를 공개하는 서울 주요 ${TOTAL_BRAND_COUNT}개 피부과 브랜드 ${TOTAL_CLINIC_COUNT}곳의 공개가만 모았습니다.`,
                  '일본 비교 기준가는 일본 주요 5개 대형 병원의 세금포함 공식가 평균이며, 상단 평균 카드에서 병원별 산출 내역을 바로 볼 수 있습니다.',
                  `엔화 환산은 네이버 금융(${bank} ${naverFx.dateLabel} 매매기준율 100엔=₩${naverFx.krwPer100Jpy.toFixed(2).replace(/\.?0+$/, '')})을 매일 자동 반영하고, 2026년 세금 환급 종료 기준 부가세 10%를 합산해 비교합니다.`
                ]
            ).map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
          {analyticsEnabled && (
            <p className="sitefoot-privacy">
              {isJa
                ? '本サイトはサービス改善のため、PostHogで閲覧・操作データ（クリック、画面の動き）を匿名で計測しています。入力内容は記録しません。ブラウザの「トラッキング拒否（Do Not Track）」設定を尊重します。'
                : '서비스 개선을 위해 PostHog로 이용 기록(클릭, 화면 이동)을 익명으로 측정합니다. 입력 내용은 기록하지 않으며, 브라우저의 추적 거부(Do Not Track) 설정을 따릅니다.'}
            </p>
          )}
          <p className="sitefoot-checked">{copy.provenanceChecked(dataset.meta.checkedDate)}</p>
        </div>
      </footer>

      <nav className="apptab" id="apptab" aria-label="Mobile Navigation">
        <button
          type="button"
          className={`apptab-btn ${activeTab === 'list' ? 'is-active' : ''}`}
          aria-current={activeTab === 'list' ? 'page' : undefined}
          onClick={() => {
            triggerHaptic(6);
            const sameTab = activeTab === 'list' && !activeClinicId;
            lastMainTabRef.current = 'list';
            setActiveTab('list');
            if (activeClinicId) {
              navigateToHome(true, 'list');
            } else {
              window.scrollTo({ top: 0, behavior: sameTab ? 'smooth' : ('instant' as ScrollBehavior) });
            }
          }}
        >
          <SvgIcon name="list" />
          <span className="apptab-lbl">{isJa ? 'ランキング' : '순위'}</span>
        </button>
        <button
          type="button"
          className={`apptab-btn ${activeTab === 'info' ? 'is-active' : ''}`}
          aria-current={activeTab === 'info' ? 'page' : undefined}
          onClick={() => {
            triggerHaptic(6);
            const sameTab = activeTab === 'info' && !activeClinicId;
            setInfoMenuId(menuId);
            lastMainTabRef.current = 'info';
            setActiveTab('info');
            if (activeClinicId) {
              navigateToHome(true);
            }
            window.scrollTo({ top: 0, behavior: sameTab ? 'smooth' : ('instant' as ScrollBehavior) });
          }}
        >
          <SvgIcon name="info" />
          <span className="apptab-lbl">{isJa ? '施術情報' : '시술정보'}</span>
        </button>
        <button
          type="button"
          className={`apptab-btn ${activeTab === 'recommend' ? 'is-active' : ''}`}
          aria-current={activeTab === 'recommend' ? 'page' : undefined}
          onClick={() => {
            triggerHaptic(6);
            const sameTab = activeTab === 'recommend' && !activeClinicId;
            lastMainTabRef.current = 'recommend';
            setActiveTab('recommend');
            if (activeClinicId) {
              navigateToHome(true);
            }
            window.scrollTo({ top: 0, behavior: sameTab ? 'smooth' : ('instant' as ScrollBehavior) });
          }}
        >
          <SvgIcon name="spark" />
          <span className="apptab-lbl">{isJa ? 'AI相談' : 'AI 상담'}</span>
        </button>
        <button
          type="button"
          className={`apptab-btn ${activeTab === 'saved' ? 'is-active' : ''}`}
          aria-current={activeTab === 'saved' ? 'page' : undefined}
          onClick={() => {
            triggerHaptic(6);
            const sameTab = activeTab === 'saved' && !activeClinicId;
            lastMainTabRef.current = 'saved';
            setActiveTab('saved');
            if (activeClinicId) {
              navigateToHome(true);
            }
            window.scrollTo({ top: 0, behavior: sameTab ? 'smooth' : ('instant' as ScrollBehavior) });
          }}
        >
          <span className="apptab-icon-wrap">
            <SvgIcon name={activeTab === 'saved' || savedClinicIds.length > 0 ? 'bookmarkFilled' : 'bookmark'} />
            {savedClinicIds.length > 0 && (
              <span className="apptab-badge num" aria-label={isJa ? `${savedClinicIds.length}件保存` : `${savedClinicIds.length}개 저장됨`}>
                {savedClinicIds.length > 99 ? '99+' : savedClinicIds.length}
              </span>
            )}
          </span>
          <span className="apptab-lbl">{isJa ? '保存' : '저장'}</span>
        </button>
      </nav>

      <FilterSheet
        open={filterOpen}
        onOpenChange={setFilterOpen}
        lang={lang}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        areaChips={areaChips}
        onAreaSelect={(id) => setArea(id as AreaId)}
        japaneseOnly={japaneseOnly}
        jpCount={jpAvailableCount}
        onToggleJapaneseOnly={() => setJapaneseOnly((prev) => !prev)}
        traitChips={traitChips}
        onToggleTrait={(id) => setTraitFilters((prev) => toggleTraitFilters(prev, id as TraitFilterId))}
        includeVat={includeVat}
        onVatChange={setIncludeVat}
        resultCount={currentRows.length}
        onReset={resetFilters}
        onHaptic={() => triggerHaptic(6)}
      />

      <DetailDrawerModal
        open={Boolean(detailPlaceId && detailRow)}
        row={detailRow}
        allPlaces={dataset.places}
        lang={lang}
        naverFx={naverFx}
        krwPer100Jpy={krwPer100Jpy}
        userLocation={userLocation}
        onClose={() => setDetailPlaceId(null)}
        onOpenJpAvg={() => {
          setDetailPlaceId(null);
          setGuideOpen(true);
        }}
        onOpenClinicPage={(placeId) => {
          setDetailPlaceId(null);
          navigateToClinic(placeId, true);
        }}
        getShareUrl={(placeId) =>
          buildClinicUrl(window.location.origin, APP_BASE_PATH, placeId, {
            lang,
            menuId,
            includeVat
          })
        }
        onShowToast={(msg) => showToast(msg)}
      />

      <GuideDrawerModal
        open={guideOpen}
        lang={lang}
        activeMenu={
          activeTab === 'info'
            ? (dataset.menus.find((m) => m.id === infoMenuId) ?? activeMenu)
            : activeMenu
        }
        onClose={() => {
          setGuideOpen(false);
        }}
      />

      <ShareQrModal
        open={shareOpen}
        lang={lang}
        shareLang={shareLang}
        shareUrl={computeCurrentUrl(shareLang)}
        shareSummary={
          shareLang === 'ja'
            ? '価格を見てドーパミン爆発！ドパガキ 美肌相場ガイド'
            : '가격 보고 도파민 터지는 도파가키 피부시세 가이드'
        }
        onChangeShareLang={setShareLang}
        onClose={() => {
          setShareOpen(false);
        }}
        onCopied={(msg) => showToast(msg, true)}
      />

      </div>
      </div>
      {createPortal(
        <Toaster
          position="top-center"
          theme="light"
          richColors
          offset={14}
          mobileOffset={{ top: 14, left: 16, right: 16 }}
          style={{ zIndex: 2147483000 }}
          toastOptions={{
            style: {
              fontFamily: 'var(--font-sans)',
              borderRadius: '16px',
              border: '1px solid var(--pink-5)',
              boxShadow: '0 8px 28px rgba(194, 41, 138, 0.16)'
            }
          }}
        />,
        document.body
      )}
    </MotionConfig>
  );
}

export default App;
