import React from 'react'
import ReactDOM from 'react-dom/client'
import { TalkApp } from './TalkApp'
import '@fontsource-variable/inter'
import '../index.css'

// The Talk app has its own storage on the phone, so it follows the system theme.
document.documentElement.classList.toggle('dark', window.matchMedia('(prefers-color-scheme: dark)').matches)

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <TalkApp />
  </React.StrictMode>,
)
