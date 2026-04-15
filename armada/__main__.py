from armada.__init__ import *
try:
    bot.run()
except Exception as e:
    logger.critical(f"Bot failed to start or crashed: {e}", exc_info=True)
    import sys
    sys.exit(1)
