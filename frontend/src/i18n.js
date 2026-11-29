import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import en from './locales/en.json';
import pl from './locales/pl.json';

const storedLanguage = localStorage.getItem('language');
const browserLanguage = navigator.language?.slice(0, 2);

i18n.use(initReactI18next).init({
  resources: { en: { translation: en }, pl: { translation: pl } },
  lng: storedLanguage || (browserLanguage === 'pl' ? 'pl' : 'en'),
  fallbackLng: 'en',
  interpolation: { escapeValue: false },
});

export default i18n;
