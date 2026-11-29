import { createElement, StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '@radix-ui/colors/pink.css';
import '@radix-ui/colors/plum.css';
import '@radix-ui/colors/sky.css';
import '@radix-ui/colors/mauve.css';
import '@/styles/tailwind.css';
import '@/styles/app.css';
import { App } from '@/App.tsx';
import { AdminRevenueView, PartnerBookingsView } from '@/components/BackofficeView.tsx';
import { initAnalytics } from '@/lib/analytics.ts';

initAnalytics();

// Heading font: loaded as a separate, non-blocking stylesheet (its Japanese subsets are
// declared per unicode-range, so only the glyphs on screen are fetched).
void import('@fontsource/zen-maru-gothic/700.css');

// 병원 예약 확인(?view=partner&place=<id>)과 어드민 매출(?view=admin)은 손님 화면과 따로 띄운다.
const params = new URLSearchParams(window.location.search);
const view = params.get('view');
const placeId = params.get('place');
const page =
  view === 'admin'
    ? createElement(AdminRevenueView)
    : view === 'partner' && placeId
      ? createElement(PartnerBookingsView, { placeId })
      : createElement(App);

const rootEl = document.getElementById('app');
if (rootEl) {
  createRoot(rootEl).render(createElement(StrictMode, null, page));
}
