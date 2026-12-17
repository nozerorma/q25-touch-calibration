import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.Enumeration;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/**
 * Tiny standalone helper executed on-device via:
 *   CLASSPATH=<dir>/touch_cal_cli.dex app_process /system/bin TouchCalCli <cmd>
 *
 * Commands:
 *   tx-set                    Prints Binder transaction ID for
 *                             IInputManager.TRANSACTION_setTouchCalibrationForInputDevice
 *   bits f1 f2 f3 f4 f5 f6    Prints 6 signed 32-bit IEEE-754 float bit patterns
 */
public final class TouchCalCli {

    private static final String STUB_DESCRIPTOR = "Landroid/hardware/input/IInputManager$Stub;";
    private static final String STUB_CLASS_NAME = "android.hardware.input.IInputManager$Stub";
    private static final String TX_FIELD_NAME = "TRANSACTION_setTouchCalibrationForInputDevice";

    public static void main(String[] args) {
        if (args.length == 0) {
            System.exit(2);
        }
        switch (args[0]) {
            case "tx-set": {
                Integer code = resolveSetCalibrationTxCode();
                if (code == null) {
                    System.exit(1);
                }
                System.out.println(code.intValue());
                break;
            }
            case "bits": {
                if (args.length != 7) {
                    System.exit(2);
                }
                StringBuilder sb = new StringBuilder();
                for (int i = 1; i <= 6; i++) {
                    float f = Float.parseFloat(args[i]);
                    if (!Float.isFinite(f)) {
                        System.exit(2);
                    }
                    if (i > 1) sb.append(' ');
                    sb.append(Float.floatToRawIntBits(f));
                }
                System.out.println(sb.toString());
                break;
            }
            default:
                System.exit(2);
        }
    }

    private static byte[] readStream(InputStream is) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream(65536);
        byte[] buf = new byte[16384];
        int n;
        while ((n = is.read(buf)) >= 0) {
            if (n > 0) out.write(buf, 0, n);
        }
        return out.toByteArray();
    }

    private static Integer resolveSetCalibrationTxCode() {
        // 1. Parse /system/framework/framework.jar DEX entries directly
        File jar = new File("/system/framework/framework.jar");
        if (jar.canRead()) {
            try (ZipFile zip = new ZipFile(jar)) {
                Enumeration<? extends ZipEntry> entries = zip.entries();
                while (entries.hasMoreElements()) {
                    ZipEntry entry = entries.nextElement();
                    if (!entry.getName().endsWith(".dex")) continue;
                    try (InputStream is = zip.getInputStream(entry)) {
                        byte[] dex = readStream(is);
                        Integer code = parseDexTransactionCode(dex, STUB_DESCRIPTOR, TX_FIELD_NAME);
                        if (code != null) return code;
                    }
                }
            } catch (Throwable ignored) {
            }
        }

        // 2. Reflection fallback
        try {
            Class<?> stub = Class.forName(STUB_CLASS_NAME);
            Field f = stub.getDeclaredField(TX_FIELD_NAME);
            f.setAccessible(true);
            return Integer.valueOf(f.getInt(null));
        } catch (Throwable ignored) {
        }

        // 3. boot-framework.vdex fallback
        File vdex = new File("/system/framework/arm64/boot-framework.vdex");
        if (vdex.canRead() && vdex.length() >= 128 && vdex.length() <= 128L * 1024L * 1024L) {
            try (FileInputStream fis = new FileInputStream(vdex)) {
                byte[] bytes = readStream(fis);
                int pos = 0;
                while (pos + 112 <= bytes.length) {
                    int idx = indexOfDexMagic(bytes, pos);
                    if (idx < 0 || idx + 112 > bytes.length) break;
                    int fileSize = ByteBuffer.wrap(bytes, idx + 32, 4).order(ByteOrder.LITTLE_ENDIAN).getInt();
                    if (fileSize >= 112 && fileSize <= bytes.length - idx) {
                        byte[] slice = new byte[fileSize];
                        System.arraycopy(bytes, idx, slice, 0, fileSize);
                        Integer code = parseDexTransactionCode(slice, STUB_DESCRIPTOR, TX_FIELD_NAME);
                        if (code != null) return code;
                    }
                    pos = idx + 4;
                }
            } catch (Throwable ignored) {
            }
        }

        return null;
    }

    private static int indexOfDexMagic(byte[] buf, int start) {
        for (int i = start; i <= buf.length - 8; i++) {
            if (buf[i] == 0x64 && buf[i + 1] == 0x65 && buf[i + 2] == 0x78 && buf[i + 3] == 0x0a && buf[i + 7] == 0x00) {
                return i;
            }
        }
        return -1;
    }

    private static Integer parseDexTransactionCode(byte[] dex, String stubDescriptor, String fieldName) {
        if (dex.length < 112) return null;
        if (dex[0] != 0x64 || dex[1] != 0x65 || dex[2] != 0x78 || dex[3] != 0x0a) return null;

        ByteBuffer bb = ByteBuffer.wrap(dex).order(ByteOrder.LITTLE_ENDIAN);
        int stringIdsSize = bb.getInt(56);
        int stringIdsOff = bb.getInt(60);
        int typeIdsSize = bb.getInt(64);
        int typeIdsOff = bb.getInt(68);
        int fieldIdsSize = bb.getInt(80);
        int fieldIdsOff = bb.getInt(84);
        int classDefsSize = bb.getInt(96);
        int classDefsOff = bb.getInt(100);

        for (int i = 0; i < classDefsSize; i++) {
            int base = classDefsOff + i * 32;
            if (base + 32 > dex.length) break;
            int classIdx = bb.getInt(base);
            String cname = getType(dex, bb, stringIdsSize, stringIdsOff, typeIdsSize, typeIdsOff, classIdx);
            if (!stubDescriptor.equals(cname)) continue;

            int classDataOff = bb.getInt(base + 24);
            int staticValuesOff = bb.getInt(base + 28);
            if (classDataOff <= 0 || staticValuesOff <= 0) return null;

            int[] p = new int[] { classDataOff };
            int staticFieldsSize = readUleb128(dex, p);
            readUleb128(dex, p); // instanceFieldsSize
            readUleb128(dex, p); // directMethodsSize
            readUleb128(dex, p); // virtualMethodsSize

            int targetOrder = -1;
            int fieldIdx = 0;
            for (int sf = 0; sf < staticFieldsSize; sf++) {
                fieldIdx += readUleb128(dex, p);
                readUleb128(dex, p); // access_flags
                String fname = getFieldName(dex, bb, stringIdsSize, stringIdsOff, fieldIdsSize, fieldIdsOff, fieldIdx);
                if (fieldName.equals(fname)) {
                    targetOrder = sf;
                    break;
                }
            }
            if (targetOrder < 0) return null;

            int[] vp = new int[] { staticValuesOff };
            int arraySize = readUleb128(dex, vp);
            if (targetOrder >= arraySize) return null;
            for (int idx = 0; idx < arraySize; idx++) {
                Integer intVal = skipEncodedValue(dex, vp);
                if (idx == targetOrder) return intVal;
            }
            return null;
        }
        return null;
    }

    private static int readUleb128(byte[] dex, int[] posRef) {
        int res = 0;
        int shift = 0;
        int p = posRef[0];
        while (p < dex.length) {
            int b = dex[p++] & 0xff;
            res |= (b & 0x7f) << shift;
            if ((b & 0x80) == 0) break;
            shift += 7;
        }
        posRef[0] = p;
        return res;
    }

    private static String getString(byte[] dex, ByteBuffer bb, int stringIdsSize, int stringIdsOff, int idx) {
        if (idx < 0 || idx >= stringIdsSize) return null;
        int off = bb.getInt(stringIdsOff + idx * 4);
        if (off < 0 || off >= dex.length) return null;
        int[] posRef = new int[] { off };
        readUleb128(dex, posRef);
        int start = posRef[0];
        int end = start;
        while (end < dex.length && dex[end] != 0) end++;
        return new String(dex, start, end - start, StandardCharsets.UTF_8);
    }

    private static String getType(
            byte[] dex, ByteBuffer bb, int stringIdsSize, int stringIdsOff, int typeIdsSize, int typeIdsOff, int idx) {
        if (idx < 0 || idx >= typeIdsSize) return null;
        int sIdx = bb.getInt(typeIdsOff + idx * 4);
        return getString(dex, bb, stringIdsSize, stringIdsOff, sIdx);
    }

    private static String getFieldName(
            byte[] dex, ByteBuffer bb, int stringIdsSize, int stringIdsOff, int fieldIdsSize, int fieldIdsOff, int idx) {
        if (idx < 0 || idx >= fieldIdsSize) return null;
        int nameIdx = bb.getInt(fieldIdsOff + idx * 8 + 4);
        return getString(dex, bb, stringIdsSize, stringIdsOff, nameIdx);
    }

    private static Integer skipEncodedValue(byte[] dex, int[] posRef) {
        if (posRef[0] >= dex.length) return null;
        int hdr = dex[posRef[0]++] & 0xff;
        int vType = hdr & 0x1f;
        int vArg = hdr >>> 5;
        switch (vType) {
            case 0x00:
            case 0x02:
            case 0x03:
            case 0x04:
            case 0x06: {
                int n = vArg + 1;
                if (posRef[0] + n > dex.length) return null;
                long v = 0L;
                for (int i = 0; i < n; i++) {
                    v |= (dex[posRef[0] + i] & 0xffL) << (8 * i);
                }
                int shift = 64 - 8 * n;
                v = (v << shift) >> shift;
                posRef[0] += n;
                return (vType == 0x04) ? Integer.valueOf((int) v) : null;
            }
            case 0x10:
            case 0x11:
            case 0x17:
            case 0x18:
            case 0x19:
            case 0x1a:
            case 0x1b:
                posRef[0] += vArg + 1;
                return null;
            case 0x1c: {
                int count = readUleb128(dex, posRef);
                for (int i = 0; i < count; i++) skipEncodedValue(dex, posRef);
                return null;
            }
            case 0x1d: {
                readUleb128(dex, posRef);
                int count = readUleb128(dex, posRef);
                for (int i = 0; i < count; i++) {
                    readUleb128(dex, posRef);
                    skipEncodedValue(dex, posRef);
                }
                return null;
            }
            default:
                return null;
        }
    }
}
