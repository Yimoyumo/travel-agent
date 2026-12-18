import { describe, expect, it } from 'vitest';
import { webMapUrl } from '@/utils/links';

describe('Amap web map link conversion', () => {
  it('converts navigation deep links into HTTPS marker links', () => {
    const url = webMapUrl('amapuri://navi?lon=120.15&lat=30.28', '西湖');
    expect(url).not.toBeNull();
    const parsed = new URL(url ?? '');
    expect(`${parsed.origin}${parsed.pathname}`).toBe('https://uri.amap.com/marker');
    expect(parsed.searchParams.get('position')).toBe('120.15,30.28');
    expect(parsed.searchParams.get('coordinate')).toBe('gaode');
    expect(parsed.searchParams.get('callnative')).toBe('0');
    expect(parsed.searchParams.get('name')).toBe('西湖');
  });

  it('converts taxi deep links into HTTPS route links', () => {
    const url = webMapUrl(
      'amapuri://drive/takeTaxi?slon=120.15&slat=30.28&sname=西湖&dlon=120.13&dlat=30.24&dname=灵隐寺',
    );
    expect(url).not.toBeNull();
    const parsed = new URL(url ?? '');
    expect(`${parsed.origin}${parsed.pathname}`).toBe('https://uri.amap.com/navigation');
    expect(parsed.searchParams.get('from')).toBe('120.15,30.28,西湖');
    expect(parsed.searchParams.get('to')).toBe('120.13,30.24,灵隐寺');
  });

  it('keeps HTTPS links and rejects unsupported or unsafe deep links', () => {
    expect(webMapUrl('https://example.com/hotel/1')).toBe('https://example.com/hotel/1');
    expect(webMapUrl('amapuri://workInAmap/createWithToken?polymericId=x')).toBeNull();
    expect(webMapUrl('amapuri://evil.com/navi?lon=1&lat=2')).toBeNull();
    expect(webMapUrl('javascript:alert(1)')).toBeNull();
    expect(webMapUrl('')).toBeNull();
    expect(webMapUrl(null)).toBeNull();
  });
});
