/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        sentinel: {
          primary: '#1A237E',       // Authority Blue — headers, buttons
          secondary: '#006241',     // Kerala Green — safe statuses
          bg: '#F8F9FA',            // Cloud White — body background
          surface: '#FFFFFF',       // Card White — panels, bubbles
          alert: '#D32F2F',         // Emergency Red — critical tags
          gold: '#FFD700',          // Accent Gold — borders, seals
          footer: '#E9ECEF',        // Footer gray
          text: '#1A1A2E',          // Primary text
          subtext: '#5A6070',       // Secondary text
          border: '#DEE2E6',        // Card/panel borders
          inputBg: '#F0F2F5',       // Input/chip background
        }
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
