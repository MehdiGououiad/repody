/** The bare root: only sends readers to the default language. */
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="fr-MA">
      <head>
        <meta httpEquiv="refresh" content="0;url=/fr/" />
      </head>
      <body>{children}</body>
    </html>
  );
}
