import { Injectable, NestMiddleware, Optional, UnauthorizedException } from '@nestjs/common';
import { Request, Response, NextFunction } from 'express';
import { AuthService } from './auth.service';
import { DEFAULT_USER_ID } from '../common/constants';
import { StorageService } from '../storage/storage.service';

const PUBLIC_PATHS = new Set([
  '/api/health',
  '/api/auth/login',
  '/api/auth/register',
  '/api/settings/supabase-bootstrap',
]);

@Injectable()
export class AuthMiddleware implements NestMiddleware {
  constructor(
    private readonly authService: AuthService,
    @Optional() private readonly storageService?: StorageService,
  ) {}

  private isLoopback(req: Request): boolean {
    const ip = req.ip || req.socket?.remoteAddress || '';
    return ip === '127.0.0.1' || ip === '::1' || ip === '::ffff:127.0.0.1';
  }

  use(req: Request, _res: Response, next: NextFunction) {
    this.storageService?.recordOriginFromRequest(req);
    const reqPath = (req.originalUrl || req.url || '').split('?')[0];
    const incomingUserId = req.headers['x-user-id'];
    delete req.headers['x-user-id'];

    const authHeader = req.headers['authorization'];
    if (authHeader && authHeader.startsWith('Bearer ')) {
      const token = authHeader.slice(7).trim();
      if (token) {
        try {
          const payload = this.authService.verifyToken(token);
          req.headers['x-user-id'] = payload.sub;
          return next();
        } catch {
          throw new UnauthorizedException('Invalid or expired authentication token.');
        }
      }
    }

    if (
      PUBLIC_PATHS.has(reqPath) ||
      /^\/api\/social-accounts\/[^/]+\/callback$/.test(reqPath) ||
      reqPath.startsWith('/api/media/public/') ||
      reqPath.startsWith('/api/docs') ||
      reqPath.startsWith('/uploads/')
    ) {
      return next();
    }

    // Allow local desktop dev UI only from loopback with explicit default demo user ID
    if (
      process.env.NODE_ENV !== 'production' &&
      this.isLoopback(req) &&
      incomingUserId === DEFAULT_USER_ID
    ) {
      req.headers['x-user-id'] = DEFAULT_USER_ID;
      return next();
    }

    throw new UnauthorizedException('Authentication required.');
  }
}
