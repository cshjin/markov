interface AppService {
  RegisterMarkovEmbedAuth(origin: string, token: string): string
  ClearMarkovEmbedAuth(handle?: string): boolean
}
interface EmbedCreateOptions {
  allowedOrigin?: string
  originAuthRef?: string
}
