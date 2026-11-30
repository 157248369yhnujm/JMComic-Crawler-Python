import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';

import '@fontsource-variable/newsreader';
import '@fontsource-variable/plus-jakarta-sans';
import '@fontsource-variable/jetbrains-mono';

import './styles/tokens.css';
import './styles/base.css';
import './styles/reader.css';

import { ReaderView } from './reader/ReaderView';

const StandaloneReaderApp: React.FC = () => {
  const [search, setSearch] = useState(() => window.location.search);

  useEffect(() => {
    const onPop = () => setSearch(window.location.search);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  return <ReaderView query={new URLSearchParams(search)} standalone={true} />;
};

ReactDOM.createRoot(document.getElementById('reader-surface')!).render(
  <React.StrictMode>
    <StandaloneReaderApp />
  </React.StrictMode>
);
