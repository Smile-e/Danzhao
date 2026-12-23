/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        navy: {
          950: '#071426',
          900: '#0b1f3a',
          800: '#102a4c',
          700: '#183b69',
          600: '#1e4d8c',
        },
        gold: {
          50: '#fdf9ee',
          100: '#f8edd2',
          200: '#eed8a0',
          400: '#d8b056',
          500: '#c59b3b',
          600: '#a67e26',
        },
      },
      fontFamily: {
        sans: [
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          '-apple-system',
          'BlinkMacSystemFont',
          '"Segoe UI"',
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
