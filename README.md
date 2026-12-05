# Kakao Web Client (GitHub Pages + Local Node Backend)

GitHub Pages에 호스팅하고 `?server=` 파라미터로 로컬 Node.js 서버(`localhost:31777` + `localhost.run` 터널)와 연동하는 웹 클라이언트 소스코드입니다.

## 포함된 파일
- `index.html`: 로그인/회원가입 및 대화방/채팅 UI 구조
- `style.css`: PC 및 모바일 반응형 스타일
- `app.js`: 입력 검증, 회원가입/로그인 전환, 타임아웃 및 네트워크 오류 안내, 실시간 이벤트(`EventSource`) 및 채팅 기능
- `manifest.webmanifest`: PWA / 홈 화면 추가 설정

## 사용 방법
1. 저장소 루트에 `index.html`, `style.css`, `app.js`, `manifest.webmanifest`를 올리고 GitHub Pages를 활성화합니다.
2. 로컬에서 백엔드(`31777` 포트)와 `localhost.run` 터널을 실행합니다.
3. `https://<사용자>.github.io/<저장소>/?server=https://<터널주소>.lhr.life` 형태로 접속합니다.
