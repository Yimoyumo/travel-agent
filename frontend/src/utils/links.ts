function trimmedValue(params: URLSearchParams, key: string): string {
  return (params.get(key) ?? '').trim();
}

export function webMapUrl(raw?: string | null, name?: string): string | null {
  if (!raw) return null;
  const value = raw.trim();
  if (!value) return null;
  if (!value.toLowerCase().startsWith('amapuri://')) {
    return /^https?:\/\//i.test(value) ? value : null;
  }
  try {
    const parsed = new URL(value);
    const host = parsed.hostname.toLowerCase();
    const path = parsed.pathname.toLowerCase();
    const params = parsed.searchParams;
    if (host === 'navi' && (path === '' || path === '/')) {
      const lon = trimmedValue(params, 'lon');
      const lat = trimmedValue(params, 'lat');
      if (!lon || !lat) return null;
      const query = new URLSearchParams({
        position: `${lon},${lat}`,
        coordinate: 'gaode',
        callnative: '0',
      });
      const label = name?.trim();
      if (label) query.set('name', label);
      return `https://uri.amap.com/marker?${query.toString()}`;
    }
    if (host === 'drive' && path === '/taketaxi') {
      const slon = trimmedValue(params, 'slon');
      const slat = trimmedValue(params, 'slat');
      const dlon = trimmedValue(params, 'dlon');
      const dlat = trimmedValue(params, 'dlat');
      if (!slon || !slat || !dlon || !dlat) return null;
      const sname = trimmedValue(params, 'sname');
      const dname = trimmedValue(params, 'dname');
      const from = [slon, slat, ...(sname ? [sname] : [])].join(',');
      const to = [dlon, dlat, ...(dname ? [dname] : [])].join(',');
      const query = new URLSearchParams({
        from,
        to,
        mode: 'car',
        coordinate: 'gaode',
        callnative: '0',
      });
      return `https://uri.amap.com/navigation?${query.toString()}`;
    }
    return null;
  } catch {
    return null;
  }
}
