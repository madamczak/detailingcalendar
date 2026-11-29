import React from 'react';
import { createRoot } from 'react-dom/client';
import './i18n.js';
import App from './pages/App.jsx';
import './styles.css';

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
