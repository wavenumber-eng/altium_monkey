#nullable enable

using System;

namespace AgentMonkey.Core.DesignObjects;

/// <summary>
/// Pure 3D rigid-body pose math (in millimetres and degrees) for Multi-Board
/// Assembly (.MbaDoc) 4x4 homogeneous transforms using Altium MBA's SharpDX
/// row-vector convention (translation in row 3: M30/M31/M32, rotation transposed
/// in the upper-left 3x3 block for v' = v * Rx * Ry * Rz + T).
/// </summary>
public static class MultiBoardMath
{
    /// <summary>3D pose of a multi-board part in millimetres and degrees.</summary>
    public readonly record struct Pose3D(double X, double Y, double Z, double RotationX, double RotationY, double RotationZ);

    /// <summary>
    /// Builds a row-major 4x4 row-vector transform matrix (M00..M33) from a 3D pose (mm, degrees).
    /// Translation sits in row 3 (M30=X, M31=Y, M32=Z, M33=1) matching Altium MBA / SharpDX.
    /// </summary>
    public static double[] FromPose(Pose3D pose)
    {
        if (!double.IsFinite(pose.X) || !double.IsFinite(pose.Y) || !double.IsFinite(pose.Z) ||
            !double.IsFinite(pose.RotationX) || !double.IsFinite(pose.RotationY) || !double.IsFinite(pose.RotationZ))
        {
            throw new ArgumentException("Multi-board 3D pose components must be finite numbers.");
        }

        double rx = pose.RotationX * (Math.PI / 180.0);
        double ry = pose.RotationY * (Math.PI / 180.0);
        double rz = pose.RotationZ * (Math.PI / 180.0);

        double cx = Math.Cos(rx), sx = Math.Sin(rx);
        double cy = Math.Cos(ry), sy = Math.Sin(ry);
        double cz = Math.Cos(rz), sz = Math.Sin(rz);

        // Row-vector form (transpose of column-vector Rz * Ry * Rx):
        double m00 = cz * cy;
        double m10 = (cz * sy * sx) - (sz * cx);
        double m20 = (cz * sy * cx) + (sz * sx);

        double m01 = sz * cy;
        double m11 = (sz * sy * sx) + (cz * cx);
        double m21 = (sz * sy * cx) - (cz * sx);

        double m02 = -sy;
        double m12 = cy * sx;
        double m22 = cy * cx;

        return new[]
        {
            m00,    m01,    m02,    0.0,
            m10,    m11,    m12,    0.0,
            m20,    m21,    m22,    0.0,
            pose.X, pose.Y, pose.Z, 1.0,
        };
    }

    /// <summary>
    /// Extracts translation (mm) from row 3 (M30/M31/M32) and Euler angles (degrees) from a row-vector 4x4 transform.
    /// </summary>
    public static Pose3D ToPose(double[] m)
    {
        if (m == null || m.Length != 16)
        {
            throw new ArgumentException("Transform matrix must have 16 elements.");
        }

        double x = Round6(m[12]);
        double y = Round6(m[13]);
        double z = Round6(m[14]);

        double sy = Math.Clamp(-m[2], -1.0, 1.0);
        double ry = Math.Asin(sy);
        double rx, rz;
        if (Math.Abs(Math.Cos(ry)) > 1e-6)
        {
            rx = Math.Atan2(m[6], m[10]);
            rz = Math.Atan2(m[1], m[0]);
        }
        else
        {
            rx = Math.Atan2(-m[9], m[5]);
            rz = 0.0;
        }

        return new Pose3D(
            x,
            y,
            z,
            Round6(rx * (180.0 / Math.PI)),
            Round6(ry * (180.0 / Math.PI)),
            Round6(rz * (180.0 / Math.PI)));
    }

    private static double Round6(double value)
    {
        double rounded = Math.Round(value, 6);
        return Math.Abs(rounded) < 1e-9 ? 0.0 : rounded;
    }
}
