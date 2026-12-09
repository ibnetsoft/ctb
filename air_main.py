"""AIR 전용 대시보드/봇 서버. CTB는 로드하지 않고 8051에서 실행한다."""
import os

os.environ["AIR_ONLY"] = "1"
os.environ.setdefault("COINBOT_PORT", "8051")

import uvicorn
import main


if __name__ == "__main__":
    uvicorn.run(main.app, host="0.0.0.0", port=int(os.environ["COINBOT_PORT"]), reload=False)
