const api = new URL(process.env.CIVIC_API_URL || 'http://127.0.0.1:28420')
if (!['http:', 'https:'].includes(api.protocol) || api.username || api.password ||
    api.pathname !== '/' || api.search || api.hash) {
  throw new Error('CIVIC_API_URL must be an HTTP(S) origin without credentials or path')
}

export default {
  poweredByHeader: false,
  devIndicators: false,
  async rewrites() {
    return [{ source: '/v1/:path*', destination: api.origin + '/v1/:path*' }]
  },
  async headers() {
    return [{
      source: '/:path*',
      headers: [
        { key: 'X-Content-Type-Options', value: 'nosniff' },
        { key: 'X-Frame-Options', value: 'DENY' },
        { key: 'Referrer-Policy', value: 'no-referrer' },
        { key: 'Content-Security-Policy', value: "base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; connect-src 'self'" },
      ],
    }]
  },
}
