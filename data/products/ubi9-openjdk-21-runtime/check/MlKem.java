import java.security.*;
import java.util.Arrays;
import javax.crypto.KEM;

public class MlKem {
  public static void main(String[] a) throws Exception {
    System.out.println("PQSTATUS:DETAIL java=" + System.getProperty("java.runtime.version"));
    KeyPair kp;
    try { kp = KeyPairGenerator.getInstance("ML-KEM-768").generateKeyPair(); }
    catch (NoSuchAlgorithmException e) { System.out.println("PQSTATUS:UNSUPPORTED " + e.getMessage()); return; }
    KEM kem = KEM.getInstance("ML-KEM");
    KEM.Encapsulated enc = kem.newEncapsulator(kp.getPublic()).encapsulate();
    byte[] back = kem.newDecapsulator(kp.getPrivate()).decapsulate(enc.encapsulation()).getEncoded();
    if (!Arrays.equals(enc.key().getEncoded(), back)) throw new RuntimeException("round-trip failed");
    // No seeded key generation in the JCA API, so FIPS 203 sizes instead of a KAT.
    if (enc.encapsulation().length != 1088) throw new RuntimeException("ciphertext size " + enc.encapsulation().length);
    if (back.length != 32) throw new RuntimeException("shared secret size " + back.length);
    System.out.println("PQSTATUS:DETAIL conformance=round-trip+fips-sizes");
    System.out.println("PQSTATUS:SUPPORTED");
  }
}
