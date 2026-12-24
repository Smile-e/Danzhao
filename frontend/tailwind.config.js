/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        apple: {
          canvas: '#f5f5f7',
          sidebar: '#f2f2f7',
          surface: '#ffffff',
          ink: '#1d1d1f',
          secondary: '#6e6e73',
          tertiary: '#86868b',
          blue: '#0071e3',
          blueHover: '#0077ed',
          green: '#248a3d',
          orange: '#b25000',
          red: '#d70015',
        },
        // 统一将旧 navy / gold 语义色映射为 Apple HIG 中性墨色与系统蓝，保证全站 7 页无视觉割裂
        navy: {
          950: '#1d1d1f',
          900: '#1d1d1f',
          800: '#2c2c2e',
          700: '#3a3a3c',
          600: '#0071e3',
        },
        gold: {
          50: '#fff8eb',
          100: '#ffefd2',
          200: '#fde0a6',
          400: '#d97706',
          500: '#b25000',
          600: '#92400e',
        },
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          '"SF Pro Text"',
          '"SF Pro Display"',
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          'sans-serif',
        ],
      },
    },
  },
  corePlugins: {
    preflight: false,
  },
  plugins: [],
};
